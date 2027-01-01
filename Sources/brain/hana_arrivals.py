#!/usr/bin/env python3
"""Waiting for the owner to arrive somewhere, and saying the one thing then.

An arrival item is the one thing to remember for a chat (WeChat or DingTalk) or
for an app's window: who or which chat, and what to say. It is kept in memory
and in <bridge>/arrivals.json, and fires once, when the owner is there:
- a chat is there once `/current` confirms which chat a chat app shows;
- a window is there when the app it is stuck to (or the front window on
  `/native/arrival`) matches the app or title asked for.

Firing tells the session of that place (`on_fire(item, place)`), nothing else.
No quiet hours, no counting, no limits: one event, one line.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import hana_chat


def _normalized(text):
    return hana_chat.normalized(text)


class Arrivals:
    def __init__(self, path=None, on_fire=None):
        self.path = Path(path) if path else None
        self.on_fire = on_fire
        self.lock = threading.RLock()
        self.items = []
        self.next = 1
        self._load()

    # ---- keeping -------------------------------------------------------------

    def _load(self):
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text("utf-8"))
            if isinstance(data, dict):
                items = [i for i in data.get("items") or [] if isinstance(i, dict) and i.get("text")]
                self.items = items
                self.next = int(data.get("next") or 1)
        except Exception:
            pass

    def _save(self):
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps({"next": self.next, "items": self.items}, ensure_ascii=False, indent=1), "utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    # ---- the tool ------------------------------------------------------------

    def tool(self, args, session_path=""):
        action = str(args.get("action") or "add").strip()
        if action == "list":
            with self.lock:
                items = [dict(i) for i in self.items]
            if not items:
                return {"ok": True, "text": "现在没有要等人的事。"}
            lines = []
            for i in items:
                where = self._where(i)
                lines.append("%s｜到%s时提醒：%s" % (i.get("id"), where, i.get("text")))
            return {"ok": True, "text": "\n".join(lines)}
        if action == "cancel":
            ident = str(args.get("id") or "").strip()
            with self.lock:
                found = next((i for i in self.items if i.get("id") == ident), None)
                if found is not None:
                    self.items = [i for i in self.items if i.get("id") != ident]
                    self._save()
            if found is None:
                return {"ok": False, "text": "没有这条（id 要用 list 里的值）。"}
            return {"ok": True, "text": "不提醒了：到%s时的那句「%s」。" % (self._where(found), found.get("text"))}
        if action != "add":
            return {"ok": False, "text": "不认识这个动作（action）：add、list 或 cancel。"}
        chat = str(args.get("chat") or "").strip()[:80]
        app = str(args.get("app") or "").strip()[:40]
        title = str(args.get("title") or args.get("window") or "").strip()[:80]
        text = str(args.get("text") or "").strip()[:400]
        if not text:
            return {"ok": False, "text": "没说要提醒什么（text 是空的）。"}
        if not chat and not app and not title:
            return {"ok": False, "text": "没说是到哪个聊天或哪个窗口（chat，或 app/title）。"}
        if app and app.isdigit():
            app = ""
        with self.lock:
            ident = "w%d" % self.next
            self.next += 1
            item = {"id": ident, "chat": chat, "app": app, "title": title, "text": text,
                    "sessionPath": str(session_path or ""), "created": time.strftime("%Y-%m-%d %H:%M:%S")}
            self.items.append(item)
            self._save()
        return {"ok": True, "text": "记下了，id=%s：到%s的时候提醒主人：%s（只提醒一次）。" % (ident, self._where(item), text)}

    @staticmethod
    def _where(item):
        if item.get("chat"):
            return "「%s」%s" % (item["chat"], ("的聊天" if not item.get("app") else "（%s）" % item["app"]))
        parts = [p for p in (item.get("app"), ("《%s》" % item["title"]) if item.get("title") else "") if p]
        return "、".join(parts) or "那个窗口"

    # ---- matching ------------------------------------------------------------

    def window_items(self):
        with self.lock:
            return [dict(i) for i in self.items if not i.get("chat") and (i.get("app") or i.get("title"))]

    @staticmethod
    def _app_match(want, seen):
        want, seen = _normalized(want), _normalized(seen)
        return bool(want and seen and (want in seen or seen in want))

    @staticmethod
    def _title_match(want, seen):
        want, seen = _normalized(want), _normalized(seen)
        return bool(want and seen and want in seen)

    def fire_chat(self, chat, chat_app=""):
        """Take every item waiting for this chat; returns them in order."""
        key = _normalized(chat)
        if not key:
            return []
        fired = []
        with self.lock:
            keep = []
            for item in self.items:
                wanted = _normalized(item.get("chat") or "")
                ok = bool(wanted) and wanted == key
                if ok and item.get("app") and chat_app:
                    ok = self._app_match(item["app"], chat_app)
                (fired if ok else keep).append(item)
            if fired:
                self.items = keep
                self._save()
        return fired

    def fire_window(self, app, title):
        """Take every item waiting for this window (by app name, or by a title it contains)."""
        fired = []
        with self.lock:
            keep = []
            for item in self.items:
                if item.get("chat"):
                    keep.append(item)
                    continue
                ok = False
                if item.get("app") and app and self._app_match(item["app"], app):
                    ok = not item.get("title") or self._title_match(item["title"], title)
                elif item.get("title") and title and self._title_match(item["title"], title):
                    ok = True
                (fired if ok else keep).append(item)
            if fired:
                self.items = keep
                self._save()
        return fired

    def fire_all(self, fired, place):
        for item in fired or []:
            cb = self.on_fire
            if callable(cb):
                try:
                    cb(item, place)
                except Exception:
                    pass
