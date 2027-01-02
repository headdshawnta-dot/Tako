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

import hana_chat
import hana_files
import hana_fills

DEFAULT_QUEUE = hana_fills.DEFAULT_QUEUE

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

def list_windows(args, native_call, hint="", ctx=None):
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


def look_at_window(args, native_call, hint="", ctx=None):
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


def fill_input(args, native_call, hint="", ctx=None):
    return hana_fills.fill_input(args, native_call, hint or "", ctx or {})


def operate_window(args, native_call, hint="", ctx=None):
    raw_steps = args.get("steps")
    steps = [s for s in (raw_steps or []) if isinstance(s, dict)][:MAX_STEPS] if isinstance(raw_steps, list) else []
    if not steps:
        return _result(False, "没有给动作（steps 是空的）。")
    window = _window_arg(args, hint)
    target, err = _resolve(native_call, window)
    if target is None:
        return _result(False, err + "，没有操作。")
    bundle = str(target.get("bundle") or "")
    session = str((ctx or {}).get("sessionPath") or "")
    if bundle == hana_chat.WECHAT and hana_fills.DEFAULT_QUEUE.for_session(session):
        return _result(False, "微信还有填写在排队，已保留。不要再点输入框或粘贴，需要取消用 fill_input 的 cancel。")
    wid = str(target.get("id") or window)
    confirmed = args.get("confirmed") is True
    began = time.monotonic()
    done: list[str] = []
    fell_short = False
    needs = None
    remaining = None
    borrowed = False
    owner_text = (ctx or {}).get("ownerText")
    for index, step in enumerate(steps):
        if time.monotonic() - began > BATCH_SECONDS:
            done.append("这一批做太久了，剩下的没有做。")
            fell_short = True
            break
        res = native_call("step", {"window": wid, "step": step, "confirmed": confirmed}, 25)
        if isinstance(res, dict) and res.get("needsFront") and not borrowed:
            # The one exception to never taking the front: the app the owner named in their own words.
            why = str(res.get("why") or "")
            if why in ("not_front", "covered") and bundle != hana_chat.WECHAT and hana_fills.named_app(owner_text, res.get("app")):
                lent = native_call("borrowFront", {"window": wid, "bundle": str(res.get("bundle") or bundle),
                                                    "still": hana_fills.BORROW_STILL_SECONDS}, 40)
                if isinstance(lent, dict) and lent.get("ok"):
                    borrowed = True
                    res = native_call("step", {"window": wid, "step": step, "confirmed": confirmed}, 25)
        if not isinstance(res, dict):
            done.append("Tako 没回应（它可能没在运行）。")
            fell_short = True
            break
        if res.get("needs"):
            needs = str(res.get("needs"))[:400]
            remaining = steps[index:]
            break
        if res.get("needsFront"):
            said = str(res.get("error") or "这一步要前台").rstrip("。")
            if bundle == hana_chat.WECHAT:
                note = "微信这一步要用真鼠标：微信要在最前面、手停一下。请主人用鼠标点一下微信窗口再说一次（不用切走 Tako 面板）；放文字用 fill_input，读消息用 read_wechat。勿用脚本、剪贴板或快捷键代填。"
            else:
                note = "这个窗口要它在最前面、手停下才能做；先换条路，换不了就把其余做完，最后说清差这一步。不要再让主人去切窗口。"
            done.append(said + "。" + note)
            fell_short = True
            break
        if not res.get("ok"):
            done.append(str(res.get("error") or "这一步没做成") + ("（这是底线，不要换办法绕过）" if res.get("refused") else ""))
            fell_short = True
            break
        done.append(str(res.get("did") or "完成"))
    native_call("endSteps", {}, 5)
    if borrowed:
        native_call("giveFrontBack", {"why": "done"}, 5)
    # A click or double click in a browser can open the system's file chooser, which
    # nothing behind the owner's back can work: close it with its own Cancel, nothing chosen.
    if bundle in hana_fills.webfill.BROWSERS and any(str(s.get("action")) in ("click", "double_click") for s in steps):
        closed = native_call("closeFileChooser", _window_cmd(wid), 5)
        if isinstance(closed, dict) and closed.get("closed"):
            done.append("这一下打开了系统的文件选择框，后台选不了文件，已经点“取消”关掉了，什么都没选。"
                        "要往网页的上传框交文件用 fill_input 的 files 和 field；传文字用 text 和 field。")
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


def run_in_app(args, native_call, hint="", ctx=None):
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


def point_at(args, native_call, hint="", ctx=None):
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


def look_at_file(args, native_call, hint="", ctx=None):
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


def read_wechat(args, native_call, hint="", ctx=None):
    """WeChat: what a chat has said lately, from the owner's own message store when it is set up."""
    src = (ctx or {}).get("wechat")
    chat = str(args.get("chat") or "").strip()
    if not chat:
        return _result(False, "没说要读哪段微信对话（chat）。")
    if src is None or not getattr(src, "available", False):
        why = getattr(src, "why", "") or "微信读取没配置"
        return _result(False, "读不到微信的消息：%s。可以先用 look_at_window 看微信窗口，或请主人把那段消息告诉你。" % why)
    try:
        limit = int(args.get("limit") or 30)
    except (TypeError, ValueError):
        limit = 30
    limit = max(1, min(limit, 200))
    try:
        import wechat_reader as reader
        with_hits = reader.find_chats(chat)
    except Exception as exc:
        return _result(False, "暂时读不到微信的消息（%s）。" % type(exc).__name__)
    if not with_hits:
        return _result(False, "没找到叫“%s”的对话" % chat)
    listed = getattr(src, "sessions", {}) or {}
    ordered = sorted(with_hits[:8], key=lambda c: listed.get(c.get("username"), 0), reverse=True)
    picked, rows = None, None
    for cand in ordered:
        try:
            rows = src.read(cand.get("username"), 0, limit)
        except Exception:
            rows = None
        if rows is not None:
            picked = cand
            break
    if picked is None:
        return _result(False, "“%s”不在当前可读的消息库里" % chat)
    if not rows:
        return _result(True, "对话：%s\n\n这段对话没有可读的消息" % picked.get("name"))
    return _result(True, "对话：%s\n\n%s" % (picked.get("name"), hana_chat.render_rows(rows)))


def chat_messages(args, native_call, hint="", ctx=None):
    """DingTalk: the messages its open chat window shows through Accessibility (never a screenshot)."""
    window = _window_arg(args, hint)
    target, err = _resolve(native_call, window)
    if target is None:
        return _result(False, err + "，没有读。")
    if str(target.get("bundle") or "") != hana_chat.DINGTALK:
        return _result(False, "钉钉的消息只从钉钉窗口里读；%s 不是钉钉窗口。" % (target.get("app") or "这个窗口"))
    res = native_call("chatMessages", {"window": str(target.get("id") or window)}, 8)
    if not isinstance(res, dict) or not res.get("ok"):
        return _result(False, "钉钉窗口没读出消息")
    current = str(res.get("chat") or "")
    want = str(args.get("chat") or "").strip()
    if want and hana_chat.normalized(want) != hana_chat.normalized(current):
        return _result(False, "钉钉现在开的是「%s」，不是「%s」。要让主人先切到那段。" % (current, want))
    lines = []
    for row in res.get("rows") or []:
        if isinstance(row, dict) and str(row.get("text") or "").strip():
            who = "我" if row.get("me") else str(row.get("who") or current)
            lines.append("[%s] %s: %s" % (row.get("time") or "", who, str(row.get("text"))[:2000]))
    latest = res.get("latest") if isinstance(res.get("latest"), dict) else {}
    if not lines and str(latest.get("text") or "").strip():
        lines.append("[%s] %s" % (latest.get("time") or "", str(latest.get("text"))[:2000]))
    head = "对话：%s" % (current or "钉钉")
    if res.get("about"):
        head += "（%s）" % str(res["about"])[:40]
    body = "\n".join(lines) if lines else "这个窗口里读不到文字消息（可能是一张卡片或图片）。"
    return _result(True, head + "\n\n" + body)


def open_chat(args, native_call, hint="", ctx=None):
    """Open a WeChat chat by its name (the native side clicks it with the real pointer, once the owner's hands rest)."""
    name = str(args.get("name") or "").strip()
    if not name:
        return _result(False, "没说要打开哪段对话（name）。")
    window = _window_arg(args, hint)
    target, err = _resolve(native_call, window or hana_chat.WECHAT)
    if target is None:
        return _result(False, err + "，没有打开。")
    if str(target.get("bundle") or "") != hana_chat.WECHAT:
        return _result(False, "只有微信的对话能按名字点开；%s 这里不行。" % (target.get("app") or "这个窗口"))
    res = native_call("openChat", {"window": str(target.get("id") or ""), "name": name}, 25)
    if not isinstance(res, dict):
        return _result(False, "Tako 没回应（它可能没在运行）。")
    if res.get("needsFront"):
        why = str(res.get("why") or "")
        if why == "hand_moving":
            return _result(False, "微信在前台，但手还在动（刚切过来或正在打字），停一下再说一次就能打开「%s」。" % name, needsFront=True)
        if why == "covered":
            return _result(False, "微信自己的另一个窗口盖着它，没能点开「%s」。" % name, needsFront=True)
        return _result(False, "微信现在不在前台，没能点开「%s」，也没有把窗口切过来。请主人用鼠标点一下微信窗口再说一次。" % name, needsFront=True)
    if res.get("ok"):
        return _result(True, "微信现在开着「%s」。" % name)
    return _result(False, str(res.get("error") or "没能打开「%s」。" % name))


def listen(args, native_call, hint="", ctx=None):
    """Class listening: start / note / read / stop, kept by the adapter's Listening object."""
    listening = (ctx or {}).get("listen")
    if listening is None:
        return _result(False, "听课这一批还没连上（Tako 的适配器没有在运行）。")
    res = listening.tool(args, native_call, hint or "")
    return _result(bool(res.get("ok")), res.get("text") or "")


def remind_at_arrival(args, native_call, hint="", ctx=None):
    """An arrival item: what to say when the owner gets to a chat or window."""
    store = (ctx or {}).get("arrivals")
    if store is None:
        return _result(False, "到场提醒现在不能用（没连上 Tako）。")
    res = store.tool(args, session_path=str((ctx or {}).get("sessionPath") or ""))
    return _result(bool(res.get("ok")), res.get("text") or "")


_DISPATCH = {
    "list_windows": list_windows,
    "look_at_window": look_at_window,
    "fill_input": fill_input,
    "operate_window": operate_window,
    "run_in_app": run_in_app,
    "point_at": point_at,
    "look_at_file": look_at_file,
    "read_wechat": read_wechat,
    "chat_messages": chat_messages,
    "open_chat": open_chat,
    "listen": listen,
    "remind_at_arrival": remind_at_arrival,
}
TOOL_NAMES = tuple(_DISPATCH)


def run_tool(name, args, native_call, window_hint="", ctx=None):
    """One tool call from the App. Never raises: trouble comes back as the fixed line the model can read."""
    try:
        handler = _DISPATCH.get(name)
        if handler is None:
            return _result(False, "没有这个工具：%s" % name)
        if not isinstance(args, dict):
            args = {}
        return handler(args, native_call, window_hint or "", ctx if isinstance(ctx, dict) else {})
    except Exception as exc:
        return _result(False, "这一步出错了（%s），没有做成。" % type(exc).__name__)
