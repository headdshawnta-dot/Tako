#!/usr/bin/env python3
"""Tako's hands as tools for any HanaAgent session (third cut: the App `tako`).

The Hana v2 App (hana-app/tako) runs inside HanaAgent and calls the adapter's
POST /tool endpoint; every tool here ends up as one of the native commands in
Sources/native/Hands.swift, through hana_server._native_call, and is shaped the
same way the original brain shaped it for the model: one text, optional images.

Every tool returns {"ok": bool, "text": str[, "images": [{mimeType, data}]]};
unexpected trouble is a fixed line, never an exception. The floor stays where
the native app put it: filling only fills and never presses Return or a send
button, a password field is refused, message-app Enter stays refused.
"""
from __future__ import annotations

import time
from pathlib import Path

import hana_files

MAX_STEPS = 40
BATCH_SECONDS = 60.0    # one operate_window call stops asking for more steps past this


def _result(ok, text, images=None, **extra):
    out = {"ok": bool(ok), "text": str(text or "")}
    if images:
        out["images"] = images
    for key, value in extra.items():
        if value is not None:
            out[key] = value
    return out


def _window_arg(args, hint=""):
    raw = args.get("window")
    if isinstance(raw, bool):
        raw = None
    if isinstance(raw, (int, float)):
        raw = str(int(raw))
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return str(hint or "")


def _window_cmd(window, extra=None):
    cmd = {"window": window} if window else {}
    if extra:
        cmd.update(extra)
    return cmd


def _image(data):
    if isinstance(data, str) and data:
        return [{"mimeType": "image/jpeg", "data": hana_files.light_base64(data)}]
    return []


def _resolve(native_call, window):
    """The window a tool acts on, resolved once by the native side. Returns (id, bundle) or (None, error text)."""
    res = native_call("resolve", _window_cmd(window), 10)
    if not isinstance(res, dict):
        return None, "Tako 没回应（它可能没在运行）。"
    if not res.get("ok"):
        return None, str(res.get("error") or "没找到这个窗口")
    return res, ""


# ---------------------------------------------------------------- the tools

def list_windows(args, native_call, hint=""):
    res = native_call("windows", {}, 15)
    if not isinstance(res, dict):
        return _result(False, "Tako 没回应（它可能没在运行）。")
    if res.get("ok") is False:
        return _result(False, str(res.get("error") or "没有拿到窗口列表"))
    lines = []
    for w in res.get("windows") or []:
        if not isinstance(w, dict):
            continue
        line = "%s｜%s｜%s" % (w.get("id"), w.get("app") or "", w.get("title") or "")
        if w.get("stuck"):
            line += "｜Tako 粘在这里"
        lines.append(line)
    return _result(True, "\n".join(lines) or "没有打开的窗口")


def look_at_window(args, native_call, hint=""):
    window = _window_arg(args, hint)
    res = native_call("look", _window_cmd(window), 30)
    if not isinstance(res, dict):
        return _result(False, "Tako 没回应（它可能没在运行）。")
    if not res.get("ok"):
        err = str(res.get("error") or "看不到这个窗口")
        if res.get("needsFront"):
            return _result(False, err + "（被前台挡着，先换条路：文件、脚本接口、聊天记录；换不了就先把其余做完，最后说清差哪一步。）",
                           needsFront=True)
        return _result(False, err)
    lines = ["窗口 id：%s" % res.get("id"), "应用：%s" % (res.get("app") or ""), "标题：%s" % (res.get("title") or "")]
    if res.get("note"):
        lines.append(str(res["note"]))
    scale = res.get("imageScale")
    if isinstance(scale, (int, float)) and scale != 1:
        lines.append("截图比例：1 个窗口坐标点 = %.3f 像素" % scale)
    if res.get("document"):
        lines.append("文件：%s" % res["document"])
    if res.get("elements"):
        lines.append("可以按的元素（编号 角色 名称 (x,y,宽,高)，编号到下次看窗口前有效）：\n" + str(res["elements"])[:14000])
    if res.get("lines"):
        lines.append("画面上的文字 (x,y,宽,高)：\n" + str(res["lines"])[:9000])
    if res.get("text") and not res.get("lines"):
        lines.append("窗口文字：\n" + str(res["text"])[:9000])
    return _result(True, "\n".join(lines), images=_image(res.get("image")))


def fill_input(args, native_call, hint=""):
    if args.get("chat"):
        return _result(False, "填到指定微信对话这一步还没接上（对话确认和排队没搬过来），这次没有填。")
    text = args.get("text") if isinstance(args.get("text"), str) else ""
    files = [str(f) for f in (args.get("files") or []) if isinstance(f, str) and f.strip()][:20]
    if not text.strip() and not files:
        return _result(False, "要填的文字和文件都是空的，没有填。")
    window = _window_arg(args, hint)
    target, err = _resolve(native_call, window)
    if target is None:
        return _result(False, err + "，没有填。")
    if "com.tencent.xinwechat" in str(target.get("bundle") or "").lower() or str(target.get("app") or "") == "微信":
        return _result(False, "微信的填字要先把对话确认下来（这一步还没接上），这次没有填。可以先用 look_at_window 看窗口，或让主人自己填。")
    wid = str(target.get("id") or window)
    res = native_call("fill", {"window": wid, "text": text, "files": files}, 40)
    if not isinstance(res, dict):
        return _result(False, "Tako 没回应（它可能没在运行）。")
    if res.get("ok"):
        return _result(True, str(res.get("message") or "已填入，没有发送，等主人自己发。"))
    problem = str(res.get("error") or "没填进去")
    if res.get("needsFront"):
        return _result(False, "还没做：" + problem + "。这个窗口要主人切过来（手停下）时才放得进去；"
                              "先换条路，换不了就把其余做完，最后说清差这一步。", needsFront=True)
    if res.get("refused"):
        problem += "（这是底线，不要换办法绕过）"
    if res.get("attempted") or res.get("unverified"):
        problem += "。已停，不要重复粘贴"
    return _result(False, problem)


def operate_window(args, native_call, hint=""):
    raw_steps = args.get("steps")
    steps = [s for s in (raw_steps or []) if isinstance(s, dict)][:MAX_STEPS] if isinstance(raw_steps, list) else []
    if not steps:
        return _result(False, "没有给动作（steps 是空的）。")
    window = _window_arg(args, hint)
    target, err = _resolve(native_call, window)
    if target is None:
        return _result(False, err + "，没有操作。")
    wid = str(target.get("id") or window)
    confirmed = args.get("confirmed") is True
    began = time.monotonic()
    done: list[str] = []
    fell_short = False
    needs = None
    remaining = None
    for index, step in enumerate(steps):
        if time.monotonic() - began > BATCH_SECONDS:
            done.append("这一批做太久了，剩下的没有做。")
            fell_short = True
            break
        res = native_call("step", {"window": wid, "step": step, "confirmed": confirmed}, 25)
        if not isinstance(res, dict):
            done.append("Tako 没回应（它可能没在运行）。")
            fell_short = True
            break
        if res.get("needs"):
            needs = str(res.get("needs"))[:400]
            remaining = steps[index:]
            break
        if not res.get("ok"):
            done.append(str(res.get("error") or "这一步没做成") + ("（这是底线，不要换办法绕过）" if res.get("refused") else ""))
            fell_short = True
            break
        done.append(str(res.get("did") or "完成"))
    native_call("endSteps", {}, 5)
    report = "\n".join(done)
    if needs is not None:
        return _result(False, report, needs=needs, remaining=remaining, done=done)
    seen = native_call("look", _window_cmd(wid), 45)
    images = []
    text = report
    if isinstance(seen, dict) and seen.get("ok"):
        text = "%s\n\n现在的窗口：%s\n可以按的元素：\n%s" % (report, seen.get("title") or "", str(seen.get("elements") or "")[:6000])
        images = _image(seen.get("image"))
    return _result(not fell_short, text, images=images)


def run_in_app(args, native_call, hint=""):
    from guards import LOCAL_NAMES, SCRIPTABLE, unsafe_script  # the same list and script floor the original brain used

    script = args.get("script") if isinstance(args.get("script"), str) else ""
    app_name = str(args.get("app") or "").strip()
    if not script.strip():
        return _result(False, "脚本是空的，没有运行。")
    window = _window_arg(args, hint)
    check_window = window
    if app_name:
        found = LOCAL_NAMES.get(app_name) or next(
            (name for name in SCRIPTABLE.values() if app_name.lower() in name.lower() or name.lower() in app_name.lower()), None)
        app_name = found if found in SCRIPTABLE.values() else None
        check_window = window or str(args.get("app") or "").strip()
    else:
        target, err = _resolve(native_call, window)
        if target is None:
            return _result(False, err + "，不知道在哪个应用里运行。")
        app_name = SCRIPTABLE.get(str(target.get("bundle") or ""))
        check_window = window or str(target.get("id") or "")
    if not app_name:
        return _result(False, "%s 没有脚本接口。" % (args.get("app") or "这个应用"))
    bundle = next(key for key, name in SCRIPTABLE.items() if name == app_name)
    problem = unsafe_script(script, app_name)
    if problem:
        return _result(False, problem)
    cmd = {"script": script, "bundle": bundle, "within": 80}
    if check_window:
        cmd["window"] = check_window  # the native side resolves it before running; the script itself only talks to its app
    res = native_call("script", cmd, 95)
    if not isinstance(res, dict):
        return _result(False, "%s 80 秒没有回应，脚本被停下了。" % app_name)
    if not res.get("ok") and not res.get("consent") and not res.get("denied") and not res.get("error"):
        return _result(False, "%s 80 秒没有回应，脚本被停下了。" % app_name)
    return _result(bool(res.get("ok")), str(res.get("output") or res.get("error") or "完成"))


def point_at(args, native_call, hint=""):
    text = str(args.get("text") or "")
    if not text.strip():
        return _result(False, "没说要标哪段文字。")
    res = native_call("point", _window_cmd(_window_arg(args, hint), {"text": text}), 30)
    if not isinstance(res, dict):
        return _result(False, "Tako 没回应（它可能没在运行）。")
    if not res.get("ok"):
        return _result(False, str(res.get("error") or "窗口上没找到这段文字，没有标。"))
    if res.get("seen", True):
        return _result(True, "标好了")
    return _result(True, "位置找到了，但这个窗口现在不在最前面，圈可能看不见。回答里也用文字说清在哪。")


def look_at_file(args, native_call, hint=""):
    path = str(args.get("path") or "").strip()
    if not path:
        return _result(False, "没说要你看哪个文件。")
    try:
        first = max(1, int(args.get("first") or 1))
    except (TypeError, ValueError):
        first = 1
    try:
        pages = hana_files.page_pictures(path, first)
    except FileNotFoundError:
        return _result(False, "这个文件不存在：%s" % path)
    except PermissionError:
        return _result(False, "这个文件读不到；请检查文件权限和系统的文件与文件夹设置。")
    except Exception as exc:
        return _result(False, "这个文件转不成图片（%s），先读它的内容。" % type(exc).__name__)
    if not pages:
        return _result(False, "这个文件转不成图片，或者已经没有更多页了。先读它的内容。")
    said = "%s：从第 %d 页起的 %d 页。一次最多 6 页，后面还有就把 first 往后传。" % (Path(path).name, first, len(pages))
    return _result(True, said, images=[{"mimeType": "image/jpeg", "data": page} for page in pages])


_DISPATCH = {
    "list_windows": list_windows,
    "look_at_window": look_at_window,
    "fill_input": fill_input,
    "operate_window": operate_window,
    "run_in_app": run_in_app,
    "point_at": point_at,
    "look_at_file": look_at_file,
}
TOOL_NAMES = tuple(_DISPATCH)


def run_tool(name, args, native_call, window_hint=""):
    """One tool call from the App. Never raises: trouble comes back as the fixed line the model can read."""
    try:
        handler = _DISPATCH.get(name)
        if handler is None:
            return _result(False, "没有这个工具：%s" % name)
        if not isinstance(args, dict):
            args = {}
        return handler(args, native_call, window_hint or "")
    except Exception as exc:
        return _result(False, "这一步出错了（%s），没有做成。" % type(exc).__name__)
