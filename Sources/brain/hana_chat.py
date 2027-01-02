"""Which conversation a chat app is showing, and what it has said lately — for Tako's HanaAgent brain.

The native app posts what it reads to /current: WeChat's top strip (titles read
locally from a picture), or the chat name DingTalk exposes through Accessibility.
One answer for both: `looking` says a click or the app coming forward may have
changed the chat, then a read says which one it is. A chat app keeps one
conversation for the whole app (`wechat`, `dingtalk`): which chat is open is
carried in the turn's context, never in the place key. Until it is confirmed,
the chat is unknown: what the owner says there goes to the app's conversation
and is never filed under the chat before.

Same rules as the original brain's chats.py, kept small on purpose: a title is
matched to WeChat's name list (exact, then one OCR slip off); a room nobody
named is matched by its members and head count; a chat known only by its title
cannot be read; a visibility-only title (no message reader set up) belongs to
this one selection. Messages are read only when the owner speaks there, and
what the thread has already been given is remembered per chat in memory, never
on disk.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import secrets
import threading
import time
import unicodedata
from pathlib import Path

WECHAT = "com.tencent.xinWeChat"
DINGTALK = "com.alibaba.DingTalkMac"
CHAT_APPS = {WECHAT: "微信", DINGTALK: "钉钉"}

LOOKING_SECONDS = 3.0       # a chat app said its chat may be changing and never said what it read: by then it is one it could not tell
SHOW_LOOKING_SECONDS = 0.5  # unconfirmed this long, the panel says 正在看… instead of a name
CONTEXT_MESSAGES = 12       # newest messages read the first time the owner speaks in a chat
MAX_MESSAGE_CHARS = 2000

COUNT_SUFFIX = re.compile(r"\s*[(（]\s*\d+\s*[)）].*$")
CLIPPED_TITLE = re.compile(r"(?:[⋯…]+|\.{2,})\s*(?:[(（]\s*\d{1,5}\s*[)）])?\s*$")


def normalized(name):
    """What is left of a chat name after OCR: no emoji, spaces or member count."""
    text = COUNT_SUFFIX.sub("", unicodedata.normalize("NFKC", str(name or "")))
    return "".join(ch for ch in text if ch.isalnum()).lower()


def digits(text):
    return "".join(ch for ch in str(text or "") if ch.isdigit())


def one_letter_off(a, b):
    """Whether two names differ by exactly one letter misread, dropped or added: what one OCR slip does to a title."""
    if a == b or abs(len(a) - len(b)) > 1 or not a or not b or (a[0] != b[0] and a[-1] != b[-1]):
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long = sorted((a, b), key=len)
    i = 0
    while i < len(short) and short[i] == long[i]:
        i += 1
    return short[i:] == long[i + 1:]


def _shown_in(name, title):
    """Whether a member's name is in a title read off the screen: as it is, or, from three letters on, with one letter misread, dropped or added."""
    if name in title:
        return True
    if len(name) < 3:
        return False
    return any(one_letter_off(name, title[i:i + size]) for size in (len(name) - 1, len(name), len(name) + 1) for i in range(len(title) - size + 1))


def group_by_members(titles, groups):
    """Which unnamed groups a title made of their members' names is: WeChat shows such a group as the others' names joined, and the head count."""
    for line in titles:
        want = normalized(line)
        if len(want) < 4:
            continue
        count = re.search(r"[(（]\s*(\d+)\s*[)）]", unicodedata.normalize("NFKC", line))
        hits = []
        for room, counted, people in groups:
            if count and int(count.group(1)) != counted:
                continue
            shown = [key for key in {normalized(person) for person in people} if key and _shown_in(key, want)]
            covered = sum(map(len, shown))
            enough = len(shown) >= min(2, len(people)) if count else len(shown) == len({normalized(person) for person in people})
            if enough and covered >= 0.8 * len(want):
                hits.append((covered, room))
        if hits:
            best = max(covered for covered, _ in hits)
            return [room for covered, room in hits if covered == best]
    return []


def chat_app(bundle):
    return "wechat" if bundle == WECHAT else "dingtalk" if bundle == DINGTALK else None


def clock(stamp):
    try:
        return time.strftime("%H:%M", time.localtime(float(stamp)))
    except Exception:
        return ""


def render_rows(rows):
    def where(message):
        if "file" not in message:
            return ""
        return "（本机路径：%s）" % message["file"] if message["file"] else "（这个文件微信还没下到本机）"

    def when(message):
        return message["time"] if isinstance(message["time"], str) else clock(message.get("time"))

    return "\n".join("[%s] %s: %s%s" % (when(m), m.get("who") or "对方", str(m.get("text") or "")[:MAX_MESSAGE_CHARS], where(m)) for m in rows)


class WeChatSource:
    """The owner's own WeChat message database (wechat_reader), only when config.json names a wxexport-compatible folder.

    Everything stays in memory; without the folder (or without its decryption pieces) available is False and
    why says so, so the brain tells the truth instead of pretending it read the chat.
    """

    def __init__(self, folder=None):
        self.available = False
        self.why = "微信读取没配置"
        self.reader = None
        self._stamps = {}
        self.names = {}
        self.sessions = {}
        self.unnamed_groups = []
        self.sizes = {}
        if isinstance(folder, str) and folder:
            try:
                import wechat_reader as reader
                if reader.enable(folder):
                    self.reader, self.available, self.why = reader, True, ""
                else:
                    self.why = "微信读取接不上（缺少解密组件或配置）"
            except Exception:
                self.why = "微信读取接不上"

    @staticmethod
    def _db_sig(reader, shard):
        root, _ = reader.account()
        path = root / "db_storage" / shard
        wal = Path(str(path) + "-wal")
        parts = [path] + ([wal] if wal.is_file() else [])
        return tuple((p.stat().st_size, p.stat().st_mtime_ns) for p in parts)

    def refresh(self):
        """Read what changed in WeChat's own files: names, the chat list, groups. Cheap once read."""
        if not self.available:
            return
        r = self.reader
        with contextlib.suppress(Exception):
            path = r.WXEXPORT / "work/namemap.json"
            stamp = path.stat().st_mtime_ns
            if self._stamps.get("names") != stamp:
                self.names = json.loads(path.read_text())["names"]
                self._stamps["names"] = stamp
        with contextlib.suppress(Exception):
            sig = self._db_sig(r, r.SESSION)
            if self._stamps.get("sessions") != sig:
                self.sessions = r.sessions() or {}
                self._stamps["sessions"] = sig
        with contextlib.suppress(Exception):
            sig = r.contact_signature()
            if self._stamps.get("groups") != sig:
                headers = r.group_headers() or {}
                self.unnamed_groups = headers.get("unnamed") or []
                self.sizes = headers.get("sizes") or {}
                self._stamps["groups"] = sig

    def read(self, username, after_id, limit):
        """Newest messages after a local_id, oldest first, with sender resolved. None when the chat's table is not there."""
        if not self.available:
            return None
        r = self.reader
        con, stats = r.open_shard()
        try:
            if stats.get("bad_mac"):
                raise RuntimeError("wal_mac_mismatch")
            return r.read_messages(con, username, after_id, limit)
        finally:
            con.close()


class ChatFollow:
    """The one answer to "which chat is open" for WeChat and DingTalk alike."""

    def __init__(self, on_change=None, wechat=None):
        self.lock = threading.RLock()
        self.on_change = on_change or (lambda: None)
        self.wechat = wechat
        self.window = None       # the chat-app window the goo is stuck to: {bundle, id, app, title}
        self.chat = None         # confirmed chat: {kind, id, name, ...} or unknown {kind: window, id: temp, unknown: True}
        self.looking_since = 0.0
        self.unknown_key = ""    # temporary place key while the chat is unconfirmed or unknown
        self.visible_selection = False
        self.shown = ""          # the last confirmed chat's name, for the panel while a click is read
        self.seen = {}           # place key -> last message id already handed to the thread (memory only)
        self.seq_last = (None, 0)
        self._timer = None
        self._stamp = None

    # ---- the window it is stuck to -------------------------------------------

    def attach(self, window):
        """Stuck to a window (from /stuck). A chat app must say which chat is open; any other window is no chat place."""
        with self.lock:
            bundle = str(window.get("bundle") or "")
            wid = str(window.get("id") or "")
            if chat_app(bundle) is None or wid in ("", "0"):
                self._clear()
                return
            same = bool(self.window) and self.window.get("bundle") == bundle and self.window.get("id") == wid
            self.window = {"bundle": bundle, "id": wid, "app": str(window.get("app") or ""), "title": str(window.get("title") or "")}
            if same and (self.chat or self.looking_since):
                return
            self.chat = None
            self.shown = ""
            self.unknown_key = ""
            self.visible_selection = False
            self._start_looking(selection=False)
            if bundle == WECHAT and self.wechat is not None and getattr(self.wechat, "available", False):
                threading.Thread(target=self.wechat.refresh, daemon=True).start()

    def leave(self):
        """The goo left the window, or went to the desktop."""
        with self.lock:
            self._clear()
            self.on_change()

    def _clear(self):
        self.window, self.chat = None, None
        self.looking_since, self.unknown_key, self.shown = 0.0, "", ""
        self.visible_selection = False
        self._stamp = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    # ---- what the app sends to /current ---------------------------------------

    def _newest(self, seq):
        """Reads arrive on connections of their own and can cross: only one sent after the last one taken counts. seq is [the app's run, its count]."""
        if not isinstance(seq, (list, tuple)) or len(seq) != 2:
            return True
        try:
            run, count = str(seq[0]), int(seq[1])
        except (TypeError, ValueError):
            return True
        last_run, last = self.seq_last
        if run == last_run and count <= last:
            return False
        self.seq_last = (run, count)
        return True

    def looking(self, bundle, seq=None, *, selection=True):
        """A click on the chat app's window, or the app coming forward: the chat may be changing. Unconfirmed until a read says what it is."""
        with self.lock:
            if not self._newest(seq):
                return
            if chat_app(bundle) is None or not self.window or self.window.get("bundle") != bundle:
                return
            if bundle == WECHAT and selection:
                self.visible_selection = True
            self._start_looking(selection=bool(selection))

    def stop_looking(self, seq=None):
        """The app left the front before reading: nothing says the chat changed."""
        with self.lock:
            if not self._newest(seq):
                return
            self.looking_since = 0.0
            self._stamp = None
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self.on_change()

    def _start_looking(self, selection=False):
        self.looking_since = time.monotonic()
        self._stamp = stamp = object()
        self._ensure_unknown_key(selection)
        if self._timer is not None:
            self._timer.cancel()
        timer = threading.Timer(LOOKING_SECONDS, self._looking_expired, args=(stamp,))
        timer.daemon = True
        self._timer = timer
        timer.start()
        self.on_change()

    def _looking_expired(self, stamp):
        with self.lock:
            if self._stamp is not stamp or not self.looking_since:
                return
            self._confirm(None, "looking")

    def _ensure_unknown_key(self, selection=False):
        w = self.window or {}
        if not w:
            return
        base = "window:%s:%s" % (w.get("bundle"), w.get("id"))
        if w.get("bundle") == WECHAT:
            if selection or not self.unknown_key or not self.unknown_key.startswith(base + ":"):
                self.unknown_key = base + ":" + secrets.token_hex(8)
        else:
            self.unknown_key = base

    def follow_header(self, titles, seq=None, settled=True, window_id="", *, reader_loading=False):
        """What WeChat's top strip read. A read taken while the chat was still drawing (settled False) counts only when the names know it."""
        with self.lock:
            if not self._newest(seq):
                return
            w = self.window
            if not w or w.get("bundle") != WECHAT:
                return
            if window_id and str(window_id) != str(w.get("id")):
                return
            titles = [str(t) for t in (titles or [])][:12]
            if not titles:
                if reader_loading:
                    return  # the local reader is still preparing: wait for its read
                if settled:
                    self._confirm(None, "header")
                return
            chat = self._open_chat(titles)
            if not settled and (chat is None or chat.get("unreadable")):
                return  # a half-drawn title reads as nonsense: it waits for the next read
            self._confirm(chat, "header")

    def follow_dingtalk(self, name, seq=None):
        """DingTalk says through Accessibility which chat is open: its name is the conversation. No name: it could not tell."""
        with self.lock:
            if not self._newest(seq):
                return
            w = self.window
            if not w or w.get("bundle") != DINGTALK:
                return
            nm = str(name or "").strip()[:80]
            self._confirm(self._dingtalk_chat(nm) if normalized(nm) else None)

    def _confirm(self, chat, how="header"):
        """The one place the chat open in a chat app is decided. None means it could not tell: a temporary key of its own, never the chat before."""
        self.looking_since = 0.0
        self._stamp = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if chat is None:
            chat = self._unknown_chat()
        if chat.get("visible"):
            window_id = str((self.window or {}).get("id") or "")
            here = self.chat or {}
            if (not self.visible_selection and here.get("visible") and here.get("window") == window_id
                    and here.get("name") == chat.get("name")):
                chat = here
            else:
                chat["window"] = window_id
            self.visible_selection = False
        self.chat = chat
        self.shown = "" if chat.get("unknown") else str(chat.get("name") or "")
        self.on_change()

    def _unknown_chat(self):
        w = self.window or {}
        self._ensure_unknown_key(False)
        key = self.unknown_key or ("window:%s:%s" % (w.get("bundle"), w.get("id")))
        return {"kind": "window", "id": key, "name": CHAT_APPS.get(chat_app(w.get("bundle")), "") or "这个窗口",
                "unknown": True}

    def _dingtalk_chat(self, name):
        return {"kind": "dingtalk", "id": "dingtalk:" + normalized(name), "name": name}

    # ---- matching WeChat's title ----------------------------------------------

    def _open_chat(self, titles):
        """The chat a title means: from the name list when the reader is set up, else by its visible title alone (this one selection)."""
        src = self.wechat
        if src is not None and getattr(src, "available", False):
            with contextlib.suppress(Exception):
                key, chat = self._which_chat(titles)
                if key:
                    return chat
                return self._by_title(titles)[1]
        if self._cut_name(titles):
            return None
        title = str(titles[0]).strip() if titles else ""
        if not normalized(title):
            return None
        # One chat is one place: the same visible title is the same conversation, whichever click read it
        return {"kind": "wechat", "id": "title:visible:" + normalized(title), "name": title,
                "visible": True, "unreadable": True}

    @staticmethod
    def _cut_name(titles):
        return bool(titles and "、" not in titles[0] and CLIPPED_TITLE.search(titles[0]))

    def _index(self):
        index = {}
        for username, name in ((self.wechat.names or {}) if self.wechat else {}).items():
            if isinstance(name, str) and (key := normalized(name)):
                index.setdefault(key, []).append({"kind": "wechat", "id": username, "name": name})
        return index

    def _candidates(self, titles):
        src = self.wechat
        with contextlib.suppress(Exception):
            src.refresh()
        index = self._index()
        keys = [key for key in map(normalized, titles) if len(key) >= 2 or "一" <= key <= "鿿"]
        for key in keys:
            if key in index:
                return key, index[key]
        listed = src.sessions or {}
        for line, key in ((line, normalized(line)) for line in titles):
            if len(key) < 4 or "、" in line:
                continue
            near = [k for k in index if abs(len(k) - len(key)) <= 1 and one_letter_off(k, key) and digits(k) == digits(key)]
            if listed:
                near = [k for k in near if any(chat["id"] in listed for chat in index[k])]
            if len(near) == 1:
                return key, index[near[0]]
        lines = [line for line in titles if len(normalized(line)) >= 4]
        groups = (src.unnamed_groups or []) if lines else []
        for line in lines:
            if rooms := group_by_members([line], groups):
                name = COUNT_SUFFIX.sub("", line).strip()
                return normalized(line), [{"kind": "wechat", "id": room, "name": name} for room in rooms]
        return None, []

    def _by_title(self, titles):
        title = next((line for line in titles if len(normalized(line)) >= 2), "")
        if not title:
            return None, None
        return normalized(title), {"kind": "wechat", "id": "title:" + normalized(title),
                                   "name": COUNT_SUFFIX.sub("", title).strip() or title, "unreadable": True}

    def _room_by_count(self, titles, rooms):
        if not titles or not all(str(c.get("id") or "").endswith("@chatroom") for c in rooms):
            return None
        key = normalized(titles[0])
        count = re.search(r"[(（]\s*(\d{1,5})\s*[)）]\s*$", titles[0])
        sizes = (self.wechat.sizes if self.wechat else {}) or {}
        if not key or not count or not rooms:
            return None
        if any(normalized(c["name"]) != key for c in rooms) and not self._cut_name(titles):
            return None
        if not all(c["id"] in sizes for c in rooms):
            return None
        matches = [c for c in rooms if sizes[c["id"]] == int(count.group(1))]
        return matches[0] if len(matches) == 1 else None

    def _cut_room(self, titles):
        prefix = normalized(titles[0])
        if len(prefix) < 4 or not self.wechat or not getattr(self.wechat, "available", False):
            return None
        rooms = [c for key, choices in self._index().items() if key.startswith(prefix) for c in choices]
        return self._room_by_count(titles, rooms)

    def _pick(self, chats):
        if len(chats) == 1:
            return chats[0]
        listed = (self.wechat.sessions or {}) if self.wechat else {}
        live = [chat for chat in chats if listed and chat["id"] in listed]
        if live:
            return max(live, key=lambda chat: listed[chat["id"]])
        here = (self.chat or {}).get("id")
        return next((chat for chat in chats if chat["id"] == here), chats[0])

    def _which_chat(self, titles):
        if self._cut_name(titles):
            return normalized(titles[0]), self._cut_room(titles)
        key, chats = self._candidates(titles)
        if not chats:
            return None, None
        if len(chats) > 1 and any(str(c["id"]).endswith("@chatroom") for c in chats):
            return key, self._room_by_count(titles, chats)
        return key, self._pick(chats)

    # ---- the place -----------------------------------------------------------

    @staticmethod
    def _chat_place_key(chat):
        kind, cid = chat.get("kind"), str(chat.get("id") or "")
        if chat.get("unknown") or kind == "window":
            return cid or "window:unknown"
        if kind in ("wechat", "dingtalk"):
            # One conversation per chat app: who the chat is with shapes the context, never the place key.
            return kind
        return cid or "window:unknown"

    @staticmethod
    def _chat_seen_key(place):
        """What the thread has been given is remembered per chat, though a chat app keeps one conversation."""
        kind = place.get("chatKind")
        if kind == "dingtalk":
            return "dingtalk:" + normalized(place.get("chatName") or "")
        if kind == "wechat":
            cid = str(place.get("chatId") or "")
            return cid if cid.startswith("title:") else "wechat:" + cid
        return str(place.get("key") or "")

    def place(self):
        """The place this chat-app window is now, or None when the goo is not stuck to a chat app. None is the chat unconfirmed/unknown."""
        with self.lock:
            w = self.window
            if not w:
                return None
            bundle, app, title, wid = w.get("bundle"), w.get("app") or "", w.get("title") or "", str(w.get("id") or "")
            looking = bool(self.looking_since)
            elapsed_ms = int((time.monotonic() - self.looking_since) * 1000) if looking else 0
            chat = self.chat or {}
            unknown = (not chat) or bool(chat.get("unknown"))
            if looking or unknown:
                # Unconfirmed: still the chat app's own conversation. What the panel shows while a click is read stays the name before.
                key = chat_app(bundle) or self.unknown_key or ("window:%s:%s" % (bundle, wid))
                return {"key": key, "app": app, "title": title, "window": wid, "chatApp": True,
                        "kind": "chat_unknown", "chat": "", "shown": self.shown if looking else "",
                        "looking": looking, "lookingMs": elapsed_ms, "unknown": unknown}
            name = str(chat.get("name") or "")
            return {"key": self._chat_place_key(chat), "app": app, "title": title, "window": wid, "chatApp": True,
                    "kind": "chat", "chat": name, "shown": name, "looking": False, "lookingMs": 0, "unknown": False,
                    "chatKind": chat.get("kind"), "chatId": chat.get("id") or "", "chatName": name,
                    "chatUnreadable": bool(chat.get("unreadable"))}

    def open_now(self):
        """What the app is told after each read: the chat it settled on, and nothing while that is unconfirmed."""
        with self.lock:
            chat = self.chat or {}
            known = bool(chat) and not self.looking_since and not chat.get("unknown")
            return {"ok": True, "chat": str(chat.get("name") or "") if known else "", "looking": bool(self.looking_since)}

    # ---- reading the chat when the owner speaks there --------------------------

    def chat_lines(self, place, native_call=None):
        """What this chat has said since the thread last saw it, read only when the owner speaks there.

        Returns (text, note): text is the lines handed to the model ("" for nothing new);
        note says honestly why the messages could not be read (None when they were read or there was nothing new).
        """
        if not place or place.get("kind") != "chat":
            return "", None
        if place.get("chatUnreadable"):
            return "", "这段聊天只按标题认得，读不到里面的消息"
        kind = place.get("chatKind")
        if kind == "dingtalk":
            return self._dingtalk_lines(place, native_call)
        if kind == "wechat":
            return self._wechat_lines(place)
        return "", None

    def _wechat_lines(self, place):
        src = self.wechat
        if src is None or not getattr(src, "available", False):
            return "", getattr(src, "why", "") or "微信读取没接上"
        key = self._chat_seen_key(place)
        username = str(place.get("chatId") or "")
        with self.lock:
            after = int(self.seen.get(key) or 0)
        try:
            rows = src.read(username, after, CONTEXT_MESSAGES)
        except Exception as exc:
            return "", "微信消息读不到：%s" % (exc,)
        if rows is None:
            return "", "微信里读不到这段聊天的消息"
        if not rows:
            return "", None
        with self.lock:
            self.seen[key] = int(rows[-1].get("id") or 0)
        return render_rows(rows), None

    def _dingtalk_lines(self, place, native_call):
        if native_call is None:
            return "", "钉钉消息要问原生才知道"
        window = str(place.get("window") or "")
        res = native_call("chatMessages", {"window": window}, timeout=8.0)
        if not isinstance(res, dict) or not res.get("ok"):
            return "", "钉钉窗口没读出消息"
        if normalized(str(res.get("chat") or "")) != normalized(place.get("chatName") or ""):
            return "", "钉钉现在开的不是这段聊天，没读它的消息"
        about = str(res.get("about") or "").strip()[:40]
        rows = []
        for row in res.get("rows") or []:
            if not isinstance(row, dict):
                continue
            text = str(row.get("text") or "")
            if not text:
                continue
            mark = hashlib.sha1(("%s|%s|%s" % (row.get("who"), row.get("time"), text)).encode("utf-8")).hexdigest()[:16]
            rows.append({"id": mark, "time": str(row.get("time") or ""), "is_me": bool(row.get("me")),
                         "who": "我" if row.get("me") else str(row.get("who") or place.get("chatName") or ""), "text": text})
        latest = res.get("latest") or {}
        if not rows and str(latest.get("text") or "").strip():
            # Nothing in the pane has words to read (a meeting card, a picture): the chat list's line says what came last.
            text = str(latest.get("text")).strip()
            mark = hashlib.sha1(("latest|%s|%s" % (latest.get("time"), text)).encode("utf-8")).hexdigest()[:16]
            rows.append({"id": mark, "time": str(latest.get("time") or ""), "is_me": False, "who": "会话列表里的最新一条", "text": text})
        if not rows:
            return "", None
        marks = [row["id"] for row in rows]
        key = self._chat_seen_key(place)
        with self.lock:
            after = self.seen.get(key)
            self.seen[key] = marks[-1]
            if about and self.chat and not self.chat.get("unknown"):
                self.chat["about"] = about
        if after in marks:
            fresh = rows[len(marks) - marks[::-1].index(after):]
        else:
            fresh = rows
        if not fresh:
            return "", None
        return render_rows(fresh), None
