#!/usr/bin/env python3
"""Filling into a window's input for Tako's HanaAgent brain.

Two routes besides the plain one, ported from the old brain (hands.py):
- a WeChat chat by its name: read the top strip (titles), match the chat wanted,
  open it when the owner asked for another chat, then fill with the proof the
  native app reads again before it pastes anything.
- a web page's field from inside the page (webfill, Chrome): the page code sets
  the box itself; nothing is clicked, nothing is submitted.

When the window needs the owner in front (needsFront), the hand-over is queued:
one per destination (conversation + chat or window), a new one replacing the
older one for the same destination. It waits up to half an hour for the owner to
get there, hands it over once their hands rest, and tells that session what
happened. An attempted paste that cannot be verified is final: 请核对，不要重复粘贴.
Nothing here sends: no Return, no send button, no message.
"""
from __future__ import annotations

import base64
import contextlib
import difflib
import secrets
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlparse

import hana_chat
import webfill

WECHAT = hana_chat.WECHAT
COMING_BACK_SECONDS = 1800   # how long a queued hand-over waits for the owner to come back to its window
PLACE_STILL_SECONDS = 3      # a queued hand-over goes in only after the owner's hands have rested this long
BORROW_STILL_SECONDS = 5     # the app the owner named comes to the front only after their hands have rested this long
GENERIC_APP_WORDS = {"microsoft", "google", "apple", "office", "app", "the"}

WHY_WORDS = {"not_front": "%s 不在前台", "covered": "%s 自己的另一个窗口盖着它",
             "hand_moving": "%s 在前台，但手一直在动"}


def _result(ok, text, **extra):
    out = {"ok": bool(ok), "text": str(text or "")}
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


def normalized(name):
    return hana_chat.normalized(name)


def digits(text):
    return "".join(ch for ch in str(text or "") if ch.isdigit())


def same_chat(want, line, *, allow_typo=True):
    """Whether a title read off WeChat is the chat asked for (same rule as the old brain's guards.same_chat)."""
    key, seen = normalized(want), normalized(line)
    if seen == key or (allow_typo and digits(seen) == digits(key) and difflib.SequenceMatcher(None, seen, key).ratio() >= 0.9):
        return True
    start, whole = (unicodedata.normalize("NFKC", t).strip().lower() for t in (want, line))
    return bool(start) and whole.startswith(start) and len(whole) > len(start) and not whole[len(start)].isalnum() and "、" not in whole


def named_app(words, app):
    """Whether the owner's own words name this app: its name, or a distinctive word of it."""
    words, app = str(words or "").lower(), str(app or "").strip().lower()
    if not app:
        return False
    if app in words:
        return True
    return any(len(part) >= 3 and part not in GENERIC_APP_WORDS and part in words for part in app.split())


def _resolve(native_call, window):
    res = native_call("resolve", {"window": window} if window else {}, 10)
    if not isinstance(res, dict):
        return None, "Tako 没回应（它可能没在运行）。"
    if not res.get("ok"):
        return None, str(res.get("error") or "没找到这个窗口")
    return res, ""


def _window_arg(args, hint=""):
    raw = args.get("window")
    if isinstance(raw, bool):
        raw = None
    if isinstance(raw, (int, float)):
        raw = str(int(raw))
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return str(hint or "")


class FillQueue:
    """One hand-over waits per destination (the session it was asked in + chat or window)."""

    def __init__(self):
        self.lock = threading.RLock()
        self.held = {}

    @staticmethod
    def _key(session, window, chat):
        return ("fill", str(session or ""), normalized(chat) if chat else str(window or ""))

    def get(self, session, window, chat):
        with self.lock:
            return self.held.get(self._key(session, window, chat))

    def for_session(self, session):
        with self.lock:
            return [self.held[k] for k in self.held if k[0] == "fill" and k[1] == str(session or "")]

    def drop(self, session, chat=None):
        """All of this session's hand-overs, or the one going to `chat`."""
        dropped = []
        with self.lock:
            for key in list(self.held):
                if key[0] != "fill" or key[1] != str(session or ""):
                    continue
                if chat is not None and key[2] != normalized(chat):
                    continue
                dropped.append(self.held.pop(key))
            for item in dropped:
                item["dropped"] = True
        return dropped

    def hold(self, session, window, chat, what, where, app, payload, run_place, native_call, teller):
        """Queue (or replace) a hand-over for this destination; returns the queued item."""
        key = self._key(session, window, chat)
        with self.lock:
            old = self.held.get(key)
            if old is not None:
                old["dropped"] = True
            item = {"key": key, "session": str(session or ""), "window": str(window or ""), "chat": chat or None,
                    "what": what, "where": where, "app": app, "payload": payload, "results": None,
                    "queued": time.time(), "dropped": False, "native_call": native_call, "teller": teller,
                    "run_place": run_place}
            self.held[key] = item
            threading.Thread(target=self._wait, args=(key, item), daemon=True).start()
        return item

    def _still_held(self, key, item):
        with self.lock:
            return self.held.get(key) is item

    def _wait(self, key, item):
        native_call, teller, run_place = item["native_call"], item["teller"], item["run_place"]
        deadline = time.time() + COMING_BACK_SECONDS
        here = False
        try:
            while self._still_held(key, item):
                if time.time() > deadline:
                    self._finish(item, {"ok": False, "stage": "expired",
                                        "error": "等了半小时，%s 还没到，%s 没放进去" % (item["app"], item["what"])})
                    return
                seen = native_call("isBack", {"window": item["window"], "still": PLACE_STILL_SECONDS}, 5)
                if not isinstance(seen, dict):
                    time.sleep(0.7)
                    continue
                if seen.get("error") and not seen.get("noAnswer"):
                    self._finish(item, {"ok": False, "stage": "window",
                                        "error": "%s 的窗口没了，%s 没放进去" % (item["app"], item["what"])})
                    return
                front = bool(seen.get("front"))
                if front and not here:
                    with contextlib.suppress(Exception):
                        native_call("followTo", {"window": item["window"]}, 5)
                    time.sleep(0.4)  # the goo and the panel move over before anything is said there
                here = front
                if seen.get("ok"):
                    if not self._still_held(key, item):
                        return
                    result = run_place(item)
                    if not isinstance(result, dict):
                        result = {"ok": False, "error": "没走通"}
                    item["results"] = result
                    if not result.get("needsFront"):
                        self._finish(item, result)
                        return
                    if result.get("targetChanged") or result.get("stage") in ("cancelled", "window"):
                        self._finish(item, result)
                        return
                    # still waiting: the chat is not the one open, or the owner's hand is moving again
                time.sleep(0.7)
        finally:
            with self.lock:
                if self.held.get(key) is item:
                    self.held.pop(key, None)
            with contextlib.suppress(Exception):
                native_call("followDone", {}, 5)

    def _finish(self, item, result):
        with self.lock:
            if self.held.get(item["key"]) is item:
                self.held.pop(item["key"], None)
        teller, session = item["teller"], item["session"]
        if not callable(teller):
            return
        what, where = item["what"], item["where"]
        if result.get("unverified") or (result.get("attempted") and not result.get("ok")):
            why = str(result.get("error") or "微信里还看不清填写结果").rstrip("。")
            line = "（%s。没有发送，请核对输入框，不要重复粘贴。）" % why
        elif result.get("ok"):
            line = "（刚才排着的一步系统已做完：%s 放进了%s的输入框，没有发送。不要再放一次。）" % (what, where)
        else:
            why = str(result.get("error") or "这一步没走通").rstrip("。")
            line = "（刚才排着的一步没做成：%s 没放进%s：%s。现在没有排着的了，主人再要就重新调 fill_input。）" % (what, where, why)
        with contextlib.suppress(Exception):
            teller(session, line)


DEFAULT_QUEUE = FillQueue()


# ---------------------------------------------------------------- WeChat, by its title

def _titles(native_call, wid):
    seen = native_call("titles", {"window": wid}, 8)
    if not isinstance(seen, dict):
        return {}, [], []
    lines = [str(t) for t in (seen.get("lines") or []) if isinstance(t, str) and str(t).strip()][:12]
    others = [str(t) for t in (seen.get("others") or []) if isinstance(t, str) and str(t).strip()][:12]
    return seen, lines, others


def _matches(want, lines):
    return bool(lines) and any(same_chat(want, line) for line in lines)


def wechat_attempt(native_call, wid, want, here, text, files, *, retry=False):
    """One attempt: prove the chat from the top strip, then fill with that proof.

    retry=True is the queued second try: it never searches WeChat and switches the chat the
    owner has open; a different chat simply waits for them to open the right one.
    """
    if not str(wid or "").isdigit() or str(wid) == "0":
        return {"ok": False, "stage": "window", "attempted": False, "error": "微信窗口未确认，没有填。"}
    seen, lines, _others = _titles(native_call, wid)
    match = _matches(want, lines)
    if not match and not here and not retry:
        opened = native_call("openChat", {"window": wid, "name": want}, 25)
        if not isinstance(opened, dict):
            return {"ok": False, "attempted": False, "error": "Tako 没回应（打开对话没有回话）。"}
        if opened.get("needsFront"):
            why = str(opened.get("why") or "not_front")
            return {"ok": False, "needsFront": True, "why": why, "id": wid, "bundle": WECHAT, "app": "微信",
                    "error": opened.get("error") or "微信不在前台，没能点开这段对话"}
        if not opened.get("ok"):
            return {"ok": False, "attempted": False, "stage": "header", "error": str(opened.get("error") or "没能点开这段对话")}
        for delay in (0.15, 0.4, 0.7):
            time.sleep(delay)
            seen, lines, _others = _titles(native_call, wid)
            if _matches(want, lines):
                match = True
                break
    elif not match and here and not retry:
        # redraws are transient: read locally again, never search by a spelling
        for delay in (0.15, 0.4, 0.7):
            time.sleep(delay)
            seen, lines, _others = _titles(native_call, wid)
            if _matches(want, lines):
                match = True
                break
    if not match:
        if retry:
            return {"ok": False, "needsFront": True, "chat_not_open": True, "why": "chat_not_open",
                    "error": "微信开着的不是「%s」" % want}
        if lines:
            return {"ok": False, "attempted": False, "stage": "header_mismatch", "targetChanged": True,
                    "error": "微信标题对不上「%s」，没有填。不能改用剪贴板、脚本或键盘重试。" % want}
        return {"ok": False, "attempted": False, "stage": "header_empty", "targetChanged": True,
                "error": "还看不清微信标题，确认不了是「%s」，没有填。" % want}
    res = native_call("fill", {"window": wid, "text": text, "files": files, "chatProof": lines}, 45)
    if not isinstance(res, dict):
        return {"ok": False, "attempted": True, "unverified": True,
                "error": "微信没有回传填写结果，请核对输入框。不要重复粘贴。"}
    return res


def _wechat_fill(text, files, native_call, wid, want, here, queue, session, teller):
    existing = queue.get(session, wid, want)
    if existing is not None and existing.get("payload") == (text, tuple(files)):
        return _result(True, "同一份内容还排着，没重复操作，未发送。")
    res = wechat_attempt(native_call, wid, want, here, text, files)
    if res.get("ok"):
        if existing is not None:
            queue.drop(session, chat=want)
        return _result(True, str(res.get("message") or "已填入，没有发送，等主人自己发。"))
    if res.get("attempted") or res.get("unverified"):
        queue.drop(session, chat=want)
        why = str(res.get("error") or "微信里还看不清填写结果").rstrip("。")
        message = why if "未发送" in why else why + "。没有发送，请核对输入框。"
        if "重复粘贴" not in why:
            message += "不要重复粘贴。"
        return _result(False, message)
    if res.get("needsFront"):
        why_key = str(res.get("why") or "")
        reason = WHY_WORDS.get(why_key, "") % "微信" if why_key in WHY_WORDS else (str(res.get("error") or "微信的输入框要用真鼠标放字").rstrip("。"))
        what = "、".join(Path(f).name for f in files) or "这段话"
        where = "微信「%s」" % want
        item = queue.hold(session, wid, want, what, where, "微信", (text, tuple(files)),
                          lambda item, _wid=wid, _want=want: wechat_attempt(native_call, _wid, _want, True, text, files, retry=True),
                          native_call, teller)
        return _result(True, _queued_message(reason, "微信", what, item))
    return _result(False, str(res.get("error") or "没填进去"))


def _queued_message(reason, app, what, item):
    return ("还没放进去，排着：%s。主人到%s、手停下时系统自己放，不用你再做什么。"
            "跟主人照实说“排着，切过去就放”，不要说已经放进去了。"
            "给同一个地方再调 fill_input 会换掉排着的这条，给别的人或窗口的各排各的，按顺序放；"
            "cancel:true 取消（带 chat 只取消给那个人的）。" % (reason, app))


# ---------------------------------------------------------------- a web page's field, from inside

def _page_runner(shown, native_call):
    """Runs Tako's own page code in the browser: run(source, within) gives (output, None), or (None, why it can't run there)."""
    app, bundle = webfill.BROWSERS[shown["bundle"]], shown["bundle"]
    wid = str(shown.get("id") or "")

    def run(source, within=15):
        result = native_call("script", {"script": source, "bundle": bundle, "within": within, "window": wid}, within + 10)
        if isinstance(result, dict) and result.get("ok"):
            return result.get("output") or "", None
        if isinstance(result, dict) and (result.get("consent") or result.get("denied")):
            return None, "%s（%s）" % (result.get("error"), app)
        if webfill.scripting_off(str((result or {}).get("error") or "")):
            return None, "%s 没开「允许 Apple 事件中的 JavaScript」（菜单 显示 › 开发者），主人打开一次，网页就都能在后台填了" % app
        return None, "%s 没有回应%s" % (app, ("：" + str(result.get("error")).strip()[:200]) if isinstance(result, dict) and result.get("error") else "")

    return app, bundle, run


def fill_page(text, field, shown, native_call):
    """Into a field of a web page behind the owner's back. (result or None, why when the page code can't run)."""
    app, bundle, run = _page_runner(shown, native_call)
    text = (text or "").rstrip("\r\n")

    listed, why = run(webfill.windows_script(app))
    if listed is None:
        return None, why
    found = webfill.which_window(listed, shown.get("title"), shown.get("frame") or {})
    if not found:
        return {"ok": False, "error": "认不出是 %s 的哪个窗口，没有填" % app}, None
    page, _address = found
    mark = secrets.token_hex(4)

    def step(name):
        output, why2 = run(webfill.run_script(app, page, name, field or "", text, mark))
        return webfill.answer(output) if why2 is None else {"error": "script", "why": why2}

    def settled():
        said = {}
        for _ in range(5):
            time.sleep(0.3)
            said = step("check")
            if said.get("ok") or said.get("error") or said.get("dup"):
                break
        return said

    said = step("start")
    if said.get("pending"):
        for again in (False, True):
            if again:  # the editor let the paste go by: its own typing
                step("reselect")
            time.sleep(webfill.SETTLE)
            step("type" if again else "paste")
            said = settled()
            if said.get("ok") or said.get("error") or said.get("dup"):
                break
    name = said.get("name") or field or "输入框"
    fields = "、".join(said.get("fields") or [])
    errors = {"which": "页面上不止一个输入框，用 field 说填哪个：%s" % fields,
              "none": "页面上没找到「%s」这个输入框。看得到的有：%s。可能要先切模式或展开那一块" % (field, fields or "没有"),
              "hidden": "「%s」现在看不见，可能要先切到对应的模式或展开那一块，没有填" % name,
              "refused": "「%s」是密码或支付信息框，不填，留给主人" % name,
              "readonly": "「%s」现在不能输入，没有填" % name,
              "gone": "页面刷新或换了，没有填完",
              "script": str(said.get("why") or ""),
              "unreadable": "%s 回的话看不懂，没有填" % app}
    if said.get("error"):
        return {"ok": False, "error": errors.get(said["error"], "没有填")}, None
    if said.get("dup"):
        return {"ok": False, "error": "「%s」里这段话出现了两遍：重复了，已停，勿再填。请主人删掉多的一遍" % name}, None
    if said.get("ok"):
        return {"ok": True, "message": "在后台填进了「%s」，读回核对一致（%s 字）。没有点任何按钮。" % (name, said.get("length", 0))}, None
    return {"ok": False, "error": "填了「%s」但读回不对，现在框里是：%s" % (name, said.get("now", ""))}, None


# ---------------------------------------------------------------- a web page's upload box, from inside

# Files go to the page in pieces as data (base64) through the browser's own page code, never through the system's file chooser.
# The files leave this Mac, so before the first hand-over to a site in a session the App asks the owner once (needs / ask).
UPLOAD_MAX = 300_000_000      # one call's total: the pieces go one by one inside the tool's own time limit (Hana tool max 600s)
UPLOAD_WAITS = (1.5, 2.5, 4)  # after set: the uploader starts on the change event, a moment later the page shows whether it did


class UploadConsent:
    """Sites the owner agreed to send files to, per asking session; memory only, a fresh start asks again."""

    def __init__(self):
        self.lock = threading.RLock()
        self.sites = {}

    def allowed(self, session, site):
        with self.lock:
            return site in self.sites.get(str(session or ""), set())

    def allow(self, session, site):
        with self.lock:
            self.sites.setdefault(str(session or ""), set()).add(site)


DEFAULT_UPLOADS = UploadConsent()


def _size_text(size):
    if size >= 1_000_000:
        return "%.1f MB" % (size / 1e6)
    if size >= 1000:
        return "%.0f KB" % (size / 1e3)
    return "%d 字节" % size


def _upload_question(site, box, paths, sizes):
    names = "、".join("%s（%s）" % (p.name, _size_text(size)) for p, size in zip(paths, sizes))
    if len(names) > 260:
        names = "、".join("%s（%s）" % (p.name, _size_text(size)) for p, size in zip(paths[:3], sizes[:3])) + " 等 %d 个文件" % len(paths)
    return "要把这些文件传到 %s 的「%s」：%s。文件会离开这台电脑，同意才传。" % (site, box, names)


def upload_page(files, field, shown, native_call, *, session="", consent=None, confirmed=False, confirmed_site=""):
    """Files into a web page's upload box behind the owner's back (`webfill.UPLOAD`). (result or None, why when the page code can't run).

    Before the first hand-over to a site in this session the result is the ask (`needs`), and nothing is sent:
    the App puts it to the owner and sends the same call again with confirmed=True and the site they agreed to once agreed.
    """
    paths = [Path(f).expanduser() for f in files]
    missing = [str(p) for p in paths if not p.is_file()]
    if missing:
        return {"ok": False, "error": "没有这个文件：%s，什么都没传" % "、".join(missing)}, None
    sizes = [p.stat().st_size for p in paths]
    total = sum(sizes)
    if total > UPLOAD_MAX:
        return {"ok": False, "error": "这些文件一共 %.1f MB，太大了：后台一次最多传 %d MB，一次少传几个" % (total / 1e6, UPLOAD_MAX // 1_000_000)}, None
    app, bundle, run = _page_runner(shown, native_call)
    listed, why = run(webfill.windows_script(app), within=30)
    if listed is None:
        return None, why
    found = webfill.which_window(listed, shown.get("title"), shown.get("frame") or {})
    if not found:
        return {"ok": False, "error": "认不出是 %s 的哪个窗口，什么都没传" % app}, None
    page, address = found
    site = urlparse(address).hostname or address[:60]
    mark = secrets.token_hex(4)

    def step(name, data=None):
        output, why2 = run(webfill.upload_script(app, page, name, field or "", data, mark), within=30)
        return webfill.answer(output) if why2 is None else {"error": "script", "why": why2}

    # A chooser opened by an earlier click would sit over the page for nothing: close it (it is the Cancel button, nothing chosen).
    closed = native_call("closeFileChooser", {"window": str(shown.get("id") or "")}, 5)
    kind = webfill.kind_of(paths)
    said = step("find", {"kind": kind})
    if said.get("error") == "button":
        said = step("catch", {"kind": kind})
    boxes = "、".join(said.get("boxes") or []) or "没有"
    errors = {"none": "页面上没找到「%s」对应的上传框。页面上的上传框有：%s。可能要先切到对应的模式或展开那一块" % (field or "", boxes),
              "which": "页面上不止一个上传框，用 field 说传到哪个（上传按钮或那一块上的字）：%s" % boxes,
              "nobox": "点了「%s」，没等到上传框出来，也没打开系统的选择框。可能要先选上传方式；look_at_window 看看现在是什么样" % said.get("button"),
              "script": said.get("why"), "unreadable": "%s 回的话看不懂，什么都没传" % app}
    if not said.get("found"):
        return {"ok": False, "error": errors.get(said.get("error"), "没找到上传框，什么都没传")}, None
    box = said.get("name") or field or "上传框"
    if len(paths) > 1 and not said.get("multiple"):
        return {"ok": False, "error": "「%s」一次只收一个文件：一个一个传，每次 files 只给一个" % box}, None
    # The one ask: these files, to this site. Once agreed, the rest of this session's hand-overs to the same site go ahead.
    # The agreement names the site the owner saw: a confirmation cannot carry over to another site the page moved to.
    store = consent if consent is not None else DEFAULT_UPLOADS
    if not store.allowed(session, site):
        agreed = confirmed and (not confirmed_site or confirmed_site == site)
        if not agreed:
            step("drop")
            question = _upload_question(site, box, paths, sizes)
            return {"ok": False, "needs": question, "ask": {"site": site, "box": box, "files": [p.name for p in paths]}}, None
        store.allow(session, site)
    said = {"ok": True}
    for path, size in zip(paths, sizes):
        said = step("file", {"name": path.name, "type": webfill.type_of(path), "size": size, "modified": int(path.stat().st_mtime * 1000)})
        if not said.get("ok"):
            break
        with path.open("rb") as handle:
            while said.get("ok") and (piece := handle.read(webfill.CHUNK)):
                said = step("chunk", base64.b64encode(piece).decode())
        if not said.get("ok"):
            break
    else:
        said = step("set")
    if not said.get("ok"):
        step("drop")
        problems = {"gone": "页面刷新或换了，上传框不在了，什么都没传", "lost": "页面没接住文件（可能刷新了），什么都没传",
                    "single": "「%s」一次只收一个文件：一个一个传" % box,
                    "accept": "「%s」不收「%s」这种文件（它只收 %s），没有传。看看是不是传错了框" % (box, said.get("name"), said.get("accept")),
                    "script": said.get("why")}
        return {"ok": False, "error": problems.get(said.get("error"), "没传进去")}, None
    given = said.get("given") or [p.name for p in paths]
    # The uploader starts on the change event; a moment later the page shows whether it did.
    seen = {}
    for wait in UPLOAD_WAITS:
        time.sleep(wait)
        seen = step("check", {"names": given})
        if seen.get("failed") or seen.get("done") or seen.get("uploading") or seen.get("percent") or seen.get("bars") or seen.get("error"):
            break
    signs = ["页面出现了文件名 %s" % "、".join(seen["seen"]) if seen.get("seen") else "",
             "进度 %s%%" % seen["percent"] if seen.get("percent") else ("有进度条" if seen.get("bars") else ""),
             "页面上写着「%s」" % seen["uploading"] if seen.get("uploading") else "",
             "页面上写着「%s」" % seen["done"] if seen.get("done") else ""]
    signs = "；".join(s for s in signs if s)
    head = "在后台把 %s 交给了 %s 的「%s」，没有打开系统的选择框，也没有点发布或提交。" % ("、".join(given), site, box)
    if isinstance(closed, dict) and closed.get("closed"):
        head += "（先关掉了一个开着的系统文件选择框。）"
    if seen.get("failed"):
        return {"ok": False, "error": "%s但页面上写着「%s」：上传没成。看一眼窗口，告诉主人差在哪" % (head, seen["failed"])}, None
    if signs:
        return {"ok": True, "message": "%s看到：%s。上传要一会儿，传完前不要保存或发布；用 look_at_window 核对传完了再接着做" % (head, signs)}, None
    return {"ok": True, "message": "%s但页面上还看不出开始上传了：look_at_window 看一眼。没开始就说清停在哪一步，不要说传好了。" % head}, None


# ---------------------------------------------------------------- the tool

def fill_input(args, native_call, hint="", ctx=None):
    """fill_input from the App: text/files into a window, a WeChat chat (chat), or a web page field (field)."""
    ctx = ctx or {}
    queue = ctx.get("queue") or DEFAULT_QUEUE
    session = str(ctx.get("sessionPath") or "")
    teller = ctx.get("teller")
    if args.get("cancel") is True:
        chat = str(args.get("chat") or "").strip() or None
        dropped = queue.drop(session, chat=chat)
        if dropped:
            return _result(True, "不放了：" + "、".join(str(m.get("what")) for m in dropped) + "。")
        return _result(True, "没有排着的。")
    text = args.get("text") if isinstance(args.get("text"), str) else ""
    files = [str(f) for f in (args.get("files") or []) if isinstance(f, str) and f.strip()][:20]
    if not text.strip() and not files:
        return _result(False, "要填的文字和文件都是空的，没有填。")
    chat = str(args.get("chat") or "").strip() or None
    field = str(args.get("field") or "").strip() or None
    window = _window_arg(args, hint)
    place = ctx.get("place") if isinstance(ctx.get("place"), dict) else {}
    # only trust the place's chat when that place is the session asking (the owner may have moved on);
    # a chat app keeps one session for the whole app, so the chat at the owner's first word is what to compare
    aligned = not ctx.get("placeKey") or ctx.get("placeKey") == place.get("key")
    owner_chat = str(ctx.get("ownerChatId") or "")
    if aligned and owner_chat and place.get("chatApp") and owner_chat != str(place.get("chatId") or ""):
        aligned = False
    place_chat = str(place.get("chatName") or "") if aligned and place.get("chatApp") and place.get("kind") == "chat" else ""

    if chat:
        target, err = _resolve(native_call, WECHAT)
        if target is None:
            return _result(False, err + "，没有填。")
        if str(target.get("bundle") or "") != WECHAT:
            return _result(False, "微信的窗口现在没找到（%s），没有填。" % (target.get("app") or "别的窗口"))
        wid = str(target.get("id") or "")
        here = bool(place_chat) and normalized(place_chat) == normalized(chat)
        if not str(wid).isdigit() or wid == "0":
            return _result(False, "微信窗口未确认，没有填。")
        return _wechat_fill(text, files, native_call, wid, chat, here, queue, session, teller)

    target, err = _resolve(native_call, window)
    if target is None:
        return _result(False, err + "，没有填。")
    bundle = str(target.get("bundle") or "")
    wid = str(target.get("id") or window)
    if bundle == WECHAT:
        if not place_chat:
            return _result(False, "还无法确认现在开的是哪段微信对话，没有填。用 chat 指定对话名，或先在微信里打开那段对话。")
        return _wechat_fill(text, files, native_call, wid, place_chat, True, queue, session, teller)

    note = ""
    upload_note = ""
    files_left = files
    if bundle in webfill.BROWSERS and files:
        consent = ctx.get("consent") if isinstance(ctx.get("consent"), UploadConsent) else DEFAULT_UPLOADS
        result, why = upload_page(files, field, target, native_call, session=session, consent=consent,
                                  confirmed=args.get("confirmed") is True,
                                  confirmed_site=str(args.get("confirmedSite") or ""))
        if result is None:
            return _result(False, "没有上传：%s。不要去点上传按钮：系统的文件选择框后台选不了。主人打开那个开关后再调一次就行；"
                                  "要是主人宁愿自己选，告诉主人在选择框里选哪个文件（%s），选好说一声再接着做"
                                  % (why, "、".join(Path(f).name for f in files)))
        if result.get("needs"):
            return _result(False, str(result["needs"]), needs=str(result["needs"]), ask=result.get("ask"))
        if not result.get("ok"):
            return _result(False, str(result.get("error") or "没有上传"))
        upload_note = str(result.get("message") or "在后台把文件交给了网页的上传框，没有点发布或提交")
        files_left = []  # already handed over: never again through the usual fill
        if not text.strip():
            return _result(True, upload_note)
    if bundle in webfill.BROWSERS and text.strip():
        result, why = fill_page(text, field, target, native_call)
        if result is not None:
            said = str(result.get("message") or result.get("error") or "没有填")
            if upload_note:
                said = upload_note + "\n" + said
            return _result(bool(result.get("ok")), said)
        note = "（网页里的后台填法没用上：%s）" % why

    res = native_call("fill", {"window": wid, "text": text, "files": files_left}, 40)
    if not isinstance(res, dict):
        return _result(False, "Tako 没回应（它可能没在运行）。" + note)
    if res.get("ok"):
        return _result(True, (upload_note + "\n" if upload_note else "") + str(res.get("message") or "已填入，没有发送，等主人自己发。") + note)
    problem = str(res.get("error") or "没填进去")
    if res.get("needsFront"):
        # The one exception to never taking the front: the app the owner named in their own words.
        if res.get("why") in ("not_front", "covered") and bundle != WECHAT and named_app(ctx.get("ownerText"), res.get("app")):
            lent = native_call("borrowFront", {"window": wid, "bundle": bundle, "still": BORROW_STILL_SECONDS}, 40)
            if isinstance(lent, dict) and lent.get("ok"):
                res2 = native_call("fill", {"window": wid, "text": text, "files": files_left}, 40)
                native_call("giveFrontBack", {"why": "done"}, 5)
                if isinstance(res2, dict) and res2.get("ok"):
                    return _result(True, (upload_note + "\n" if upload_note else "") + str(res2.get("message") or "已填入，没有发送，等主人自己发。") + note)
                if isinstance(res2, dict) and not res2.get("needsFront"):
                    res = res2
                    problem = str(res2.get("error") or "没填进去")
                elif isinstance(res2, dict):
                    res = res2
        if res.get("needsFront"):
            app_name = str(res.get("app") or "那个窗口")
            why_key = str(res.get("why") or "")
            reason = WHY_WORDS.get(why_key, "") % app_name if why_key in WHY_WORDS else problem.rstrip("。")
            what = "、".join(Path(f).name for f in files_left) or "这段话"
            item = queue.hold(session, wid, None, what, app_name, app_name, (text, tuple(files_left)),
                              lambda item, _wid=wid: native_call("fill", {"window": _wid, "text": text, "files": files_left}, 40),
                              native_call, teller)
            return _result(True, _queued_message(reason, app_name, what, item))
    if res.get("refused"):
        problem += "（这是底线，不要换办法绕过）"
    if res.get("attempted") or res.get("unverified"):
        problem += "。已停，不要重复粘贴"
    return _result(False, problem + note)
