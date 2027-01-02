"""hana_server against a fake HanaAgent and a fake native app. Run: python3 tests/test_hana_server.py.

Nothing real is touched: TAKO_HOME points at a temp folder, the HanaAgent
server is tests/test_hanako_link.py's fake, and the native side is played by
this test through /native/next and /native/result.
"""
import base64
import json
import os
import pathlib
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "Sources/brain"))
sys.path.insert(0, str(ROOT / "tests"))

import test_hanako_link as fh  # noqa: E402

HOME = tempfile.mkdtemp(prefix="tako-home-")
FAKE = fh.FakeHanaAgent()
INFO = os.path.join(HOME, "server-info.json")
with open(INFO, "w", encoding="utf-8") as fh_out:
    json.dump({"port": FAKE.port, "token": "tok"}, fh_out)
os.environ["TAKO_HOME"] = HOME
os.environ["HANA_SERVER_INFO"] = INFO

import hana_server  # noqa: E402
import hana_chat  # noqa: E402
import hana_files  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

TOKEN = "tok1"
WECHAT = hana_chat.WECHAT
DINGTALK = hana_chat.DINGTALK
SEQ_RUN = 0

NATIVE_HANDLERS = {}
NATIVE_LOG = []


def setUpModule():
    hana_server._TOKEN = TOKEN
    global SERVER, PORT
    SERVER = ThreadingHTTPServer(("127.0.0.1", 0), hana_server.Handler)
    PORT = SERVER.server_address[1]
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()
    threading.Thread(target=native_loop, daemon=True).start()


def tearDownModule():
    SERVER.shutdown()
    FAKE.close()


def get(path):
    url = "http://127.0.0.1:%d%s?t=%s" % (PORT, path, TOKEN) if "?" not in path else "http://127.0.0.1:%d%s&t=%s" % (PORT, path, TOKEN)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def post(path, body):
    url = "http://127.0.0.1:%d%s?t=%s" % (PORT, path, TOKEN)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with opener.open(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def native_loop():
    """Play the native app for every command the adapter drops: answer by command name."""
    while True:
        try:
            cmd = get("/native/next")
        except Exception:
            time.sleep(0.2)
            continue
        if not isinstance(cmd, dict) or not cmd.get("id"):
            continue
        NATIVE_LOG.append(cmd)
        handler = NATIVE_HANDLERS.get(cmd.get("command"))
        try:
            result = handler(cmd) if handler else {"ok": False, "error": "unhandled %s" % cmd.get("command")}
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        try:
            post("/native/result", {"id": cmd["id"], "result": result})
        except Exception:
            pass


def wait_turn(key, timeout=20):
    deadline = time.time() + timeout
    turn = None
    while time.time() < deadline:
        snap = get("/state")
        turn = (snap.get("turns") or {}).get(key)
        if turn and turn.get("state") in ("done", "failed"):
            break
        time.sleep(0.1)
    return turn


def sessions():
    return json.loads((hana_server.BRIDGE / "sessions.json").read_text("utf-8"))["sessions"]


class HanaServerTest(unittest.TestCase):
    def setUp(self):
        global SEQ_RUN
        SEQ_RUN += 1
        self.seq_run = "t%d" % SEQ_RUN
        self.seq_n = 0
        NATIVE_HANDLERS.clear()
        NATIVE_LOG.clear()
        post("/desktop", {})

    def seq(self):
        self.seq_n += 1
        return [self.seq_run, self.seq_n]

    def say(self, text, files=None, points=None):
        return post("/panel-say", {"text": text, "files": files or [], "points": points or []})

    def look_ok(self, cmd):
        return {"ok": True, "app": "Safari", "title": "Example", "text": "页面上的字"}

    # ---- the first cut, still holds -----------------------------------------

    def test_token_is_required(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            opener.open("http://127.0.0.1:%d/state" % PORT, timeout=5)
            self.fail("没有令牌也能读")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 403)

    def test_place_follows_the_window_it_is_stuck_to(self):
        post("/stuck", {"app": "Safari", "bundle": "com.apple.Safari", "title": "Example", "id": "42", "documentKey": ""})
        snap = get("/state")
        self.assertEqual(snap["place"]["key"], "window:com.apple.Safari:42")
        self.assertEqual(snap["place"]["title"], "Example")
        gen = snap["gen"]
        self.assertTrue(get("/state?after=%d" % gen).get("unchanged"))
        post("/desktop", {})
        self.assertEqual(get("/state")["place"]["key"], "desktop")

    def test_saying_on_a_window_brings_its_context_and_reply(self):
        post("/stuck", {"app": "Safari", "bundle": "com.apple.Safari", "title": "Example", "id": "42", "documentKey": ""})
        key = "window:com.apple.Safari:42"
        look_calls = []

        def look(cmd):
            look_calls.append(cmd)
            return {"ok": True, "app": "Safari", "title": "Example",
                    "text": "页面上的字", "elements": "[0] AXButton 「发送」 (1,2,3,4)", "image": "AAAA"}

        NATIVE_HANDLERS["look"] = look
        r = post("/panel-say", {"text": "这个窗口在说什么", "key": key,
                                "files": ["/tmp/a.pdf"], "points": [{"n": 1, "kind": "按钮", "name": "发送", "at": [1, 2, 3, 4]}]})
        self.assertTrue(r.get("ok"), r)
        turn = wait_turn(key)
        self.assertIsNotNone(turn)
        self.assertEqual(turn.get("state"), "done", turn)
        self.assertEqual(turn.get("reply"), "收到，我看看。")
        self.assertEqual(turn.get("error"), None)
        self.assertEqual(look_calls[0].get("command"), "look")
        self.assertEqual(look_calls[0].get("window"), "42")

        # what HanaAgent got: the window's text, the circle, the file, the owner's words, the screenshot
        msg = FAKE.seen[-1]
        self.assertEqual(msg.get("type"), "prompt")
        self.assertIn("这个窗口在说什么", msg.get("text"))
        self.assertIn("页面上的字", msg.get("text"))
        self.assertIn("发送", msg.get("text"))
        self.assertIn("/tmp/a.pdf", msg.get("text"))
        self.assertEqual(msg.get("images"), [{"mimeType": "image/jpeg", "data": "AAAA"}])
        # the place got a new Hanako session, kept in the table
        self.assertTrue(any(c.get("agentId") == "hanako" for c in FAKE.created))
        self.assertEqual(sessions()[key]["sessionId"], "sess_made")

        hist = get("/history?key=" + urllib.parse.quote(key))
        self.assertTrue(hist.get("ok"))
        self.assertEqual([m["role"] for m in hist["messages"]], ["user", "assistant"])
        self.assertEqual(hist["messages"][1]["text"], "在。")

    # ---- batch 2: which chat is open ---------------------------------------

    def test_wechat_looking_confirm_and_switching_never_reuses_the_chat_before(self):
        post("/stuck", {"app": "微信", "bundle": WECHAT, "title": "", "id": "7", "documentKey": ""})
        place = get("/state")["place"]
        self.assertTrue(place.get("chatApp"))
        self.assertEqual(place["kind"], "chat_unknown")
        self.assertTrue(place["looking"])
        self.assertEqual(place["chat"], "")
        self.assertTrue(place["key"].startswith("window:%s:7:" % WECHAT), place)

        reply = post("/current", {"looking": True, "bundle": WECHAT, "selection": True, "seq": self.seq()})
        self.assertTrue(reply.get("ok"))
        self.assertTrue(reply.get("looking"))
        self.assertEqual(reply.get("chat"), "")
        self.assertIsInstance(reply.get("ms"), int)

        reply = post("/current", {"titles": ["张三"], "settled": True, "windowID": "7",
                                  "readerLoading": False, "seq": self.seq()})
        self.assertFalse(reply.get("looking"))
        self.assertEqual(reply.get("chat"), "张三")
        place = get("/state")["place"]
        first_key = place["key"]
        self.assertTrue(first_key.startswith("title:visible:"), place)
        self.assertEqual(place["kind"], "chat")
        self.assertEqual(place["chatName"], "张三")
        self.assertTrue(place["chatUnreadable"])

        # a scroll redraws the same title without a click: same conversation
        post("/current", {"titles": ["张三"], "settled": True, "windowID": "7", "seq": self.seq()})
        self.assertEqual(get("/state")["place"]["key"], first_key)

        # a click: unconfirmed, so the place is a temporary key, never the chat before
        reply = post("/current", {"looking": True, "bundle": WECHAT, "selection": True, "seq": self.seq()})
        self.assertTrue(reply.get("looking"))
        self.assertEqual(reply.get("chat"), "")
        place = get("/state")["place"]
        temp_key = place["key"]
        self.assertNotEqual(temp_key, first_key)
        self.assertTrue(temp_key.startswith("window:%s:7:" % WECHAT), place)
        self.assertEqual(place["kind"], "chat_unknown")
        self.assertEqual(place["chat"], "")

        # the same chat, clicked again: the same conversation, not a new one
        reply = post("/current", {"titles": ["张三"], "settled": True, "windowID": "7", "seq": self.seq()})
        self.assertEqual(reply.get("chat"), "张三")
        self.assertEqual(get("/state")["place"]["key"], first_key)

        # then a click and a read that names another chat: a conversation of its own
        post("/current", {"looking": True, "bundle": WECHAT, "selection": True, "seq": self.seq()})
        reply = post("/current", {"titles": ["李四"], "settled": True, "windowID": "7", "seq": self.seq()})
        self.assertEqual(reply.get("chat"), "李四")
        second_key = get("/state")["place"]["key"]
        self.assertTrue(second_key.startswith("title:visible:"))
        self.assertNotIn(second_key, (first_key, temp_key))

    def test_unconfirmed_talk_is_not_filed_under_the_chat_before(self):
        NATIVE_HANDLERS["look"] = lambda cmd: {"ok": True, "app": "微信", "title": ""}
        post("/stuck", {"app": "微信", "bundle": WECHAT, "title": "", "id": "41", "documentKey": ""})
        post("/current", {"titles": ["甲"], "settled": True, "windowID": "41", "seq": self.seq()})
        key_a = get("/state")["place"]["key"]
        self.assertTrue(self.say("第一段的话").get("ok"))
        self.assertEqual(wait_turn(key_a).get("state"), "done")
        self.assertIn(key_a, sessions())

        # the owner clicks; nothing says which chat yet, and the owner speaks
        post("/current", {"looking": True, "bundle": WECHAT, "selection": True, "seq": self.seq()})
        key_temp = get("/state")["place"]["key"]
        self.assertEqual(get("/state")["place"]["kind"], "chat_unknown")
        self.assertNotEqual(key_temp, key_a)
        self.assertTrue(self.say("还没确认的话").get("ok"))
        self.assertEqual(wait_turn(key_temp).get("state"), "done")
        self.assertIn(key_temp, sessions())

        post("/current", {"titles": ["乙"], "settled": True, "windowID": "41", "seq": self.seq()})
        key_b = get("/state")["place"]["key"]
        self.assertNotIn(key_b, (key_a, key_temp))
        self.assertTrue(self.say("第二段的话").get("ok"))
        self.assertEqual(wait_turn(key_b).get("state"), "done")
        self.assertIn(key_b, sessions())
        prompt = FAKE.seen[-1].get("text")
        self.assertIn("第二段的话", prompt)
        self.assertNotIn("第一段", prompt)

    def test_dingtalk_chat_follows_the_name_accessibility_reads(self):
        post("/stuck", {"app": "钉钉", "bundle": DINGTALK, "title": "", "id": "9", "documentKey": ""})
        place = get("/state")["place"]
        self.assertEqual(place["key"], "window:%s:9" % DINGTALK)
        self.assertTrue(place["looking"])

        reply = post("/current", {"bundle": DINGTALK, "chat": "项目组", "seq": self.seq()})
        self.assertEqual(reply.get("chat"), "项目组")
        self.assertFalse(reply.get("looking"))
        self.assertEqual(get("/state")["place"]["key"], "dingtalk:项目组")

        # a click: unknown until a name is read again
        reply = post("/current", {"looking": True, "bundle": DINGTALK, "selection": False, "seq": self.seq()})
        self.assertTrue(reply.get("looking"))
        self.assertEqual(get("/state")["place"]["key"], "window:%s:9" % DINGTALK)
        self.assertEqual(get("/state")["place"]["kind"], "chat_unknown")

        # the same chat name is the same conversation
        post("/current", {"bundle": DINGTALK, "chat": "项目组", "seq": self.seq()})
        self.assertEqual(get("/state")["place"]["key"], "dingtalk:项目组")

        # another chat, and a late read that must not override it
        stale = self.seq()
        post("/current", {"bundle": DINGTALK, "chat": "另一个群", "seq": self.seq()})
        self.assertEqual(get("/state")["place"]["key"], "dingtalk:另一个群")
        post("/current", {"bundle": DINGTALK, "chat": "项目组", "seq": stale})
        self.assertEqual(get("/state")["place"]["key"], "dingtalk:另一个群")

    def test_chat_that_never_reads_back_is_unknown_not_the_chat_before(self):
        old = hana_chat.LOOKING_SECONDS
        hana_chat.LOOKING_SECONDS = 0.25
        try:
            post("/stuck", {"app": "微信", "bundle": WECHAT, "title": "", "id": "71", "documentKey": ""})
            post("/current", {"looking": True, "bundle": WECHAT, "selection": True, "seq": self.seq()})
            temp = get("/state")["place"]["key"]
            time.sleep(0.6)
            place = get("/state")["place"]
            self.assertFalse(place["looking"], place)
            self.assertTrue(place["unknown"], place)
            self.assertEqual(place["chat"], "")
            self.assertEqual(place["kind"], "chat_unknown")
            self.assertEqual(place["key"], temp)
        finally:
            hana_chat.LOOKING_SECONDS = old
            post("/desktop", {})

    def test_window_without_id_gets_a_temporary_key_never_desktop(self):
        post("/stuck", {"app": "Preview", "bundle": "com.example.editor", "title": "未命名文档", "id": "0", "documentKey": ""})
        first = get("/state")["place"]
        self.assertTrue(first["key"].startswith("window:temp:com.example.editor:"), first)
        self.assertNotEqual(first["key"], "desktop")
        self.assertEqual(first["kind"], "window")
        post("/stuck", {"app": "Preview", "bundle": "com.example.editor", "title": "未命名文档", "id": "0", "documentKey": ""})
        second = get("/state")["place"]
        self.assertNotEqual(first["key"], second["key"])

    # ---- batch 2: reading the chat only when the owner speaks there ---------

    def test_dingtalk_messages_read_only_on_a_speaking_turn_and_fed_once(self):
        post("/stuck", {"app": "钉钉", "bundle": DINGTALK, "title": "", "id": "19", "documentKey": ""})
        post("/current", {"bundle": DINGTALK, "chat": "项目群", "seq": self.seq()})
        self.assertEqual(get("/state")["place"]["key"], "dingtalk:项目群")

        def look(cmd):
            return {"ok": True, "app": "钉钉", "title": "项目群"}

        calls_seen = {"n": 0}

        def chat_messages(cmd):
            calls_seen["n"] += 1
            rows = [{"me": False, "who": "老王", "time": "10:01", "text": "第一条消息内容"},
                    {"me": True, "who": "", "time": "10:02", "text": "第二条消息内容"}]
            if calls_seen["n"] > 1:
                rows.append({"me": False, "who": "老王", "time": "10:03", "text": "第三条新消息内容"})
            return {"ok": True, "chat": "项目群", "about": "", "rows": rows}

        NATIVE_HANDLERS["look"] = look
        NATIVE_HANDLERS["chatMessages"] = chat_messages
        self.assertEqual([c for c in NATIVE_LOG if c.get("command") == "chatMessages"], [])

        self.assertTrue(self.say("现在说什么了").get("ok"))
        turn = wait_turn("dingtalk:项目群")
        self.assertEqual(turn.get("state"), "done", turn)
        first_prompt = FAKE.seen[-1].get("text")
        self.assertIn("第一条消息内容", first_prompt)
        self.assertIn("第二条消息内容", first_prompt)
        calls = [c for c in NATIVE_LOG if c.get("command") == "chatMessages"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get("window"), "19")

        self.assertTrue(self.say("又说什么了").get("ok"))
        deadline = time.time() + 20
        while time.time() < deadline:
            if len(FAKE.seen) >= 4 and FAKE.seen[-1].get("type") == "prompt" and "又说什么了" in str(FAKE.seen[-1].get("text")):
                break
            time.sleep(0.1)
        second_prompt = FAKE.seen[-1].get("text")
        self.assertIn("第三条新消息内容", second_prompt)
        self.assertNotIn("第一条消息内容", second_prompt)
        self.assertNotIn("第二条消息内容", second_prompt)

    def test_wechat_messages_use_the_reader_when_it_is_configured(self):
        class FakeWeChat:
            available = True
            why = ""
            names = {"wxid_zhang": "张三"}
            sessions = {"wxid_zhang": 100}
            unnamed_groups = []
            sizes = {}

            def __init__(self):
                self.reads = []

            def refresh(self):
                pass

            def read(self, username, after_id, limit):
                self.reads.append((username, after_id, limit))
                rows = [{"id": 1, "time": "10:01", "is_me": False, "who": "张三", "text": "微信里的一句"},
                        {"id": 2, "time": "10:02", "is_me": True, "who": "我", "text": "我回的一句"}]
                return [r for r in rows if r["id"] > after_id][-limit:]

        fake = FakeWeChat()
        old, old_look = hana_server._CHAT.wechat, NATIVE_HANDLERS.get("look")
        hana_server._CHAT.wechat = fake
        NATIVE_HANDLERS["look"] = lambda cmd: {"ok": True, "app": "微信", "title": "张三"}
        try:
            post("/stuck", {"app": "微信", "bundle": WECHAT, "title": "", "id": "31", "documentKey": ""})
            post("/current", {"titles": ["张三"], "settled": True, "windowID": "31", "seq": self.seq()})
            self.assertEqual(get("/state")["place"]["key"], "wechat:wxid_zhang")
            self.assertEqual(fake.reads, [])  # nothing is read while the owner is not speaking there

            self.assertTrue(self.say("看看微信").get("ok"))
            turn = wait_turn("wechat:wxid_zhang")
            self.assertEqual(turn.get("state"), "done", turn)
            prompt = FAKE.seen[-1].get("text")
            self.assertIn("微信里的一句", prompt)
            self.assertIn("我回的一句", prompt)
            self.assertEqual(fake.reads, [("wxid_zhang", 0, hana_chat.CONTEXT_MESSAGES)])

            self.assertTrue(self.say("新的呢").get("ok"))
            deadline = time.time() + 20
            while time.time() < deadline:
                if len(fake.reads) >= 2:
                    break
                time.sleep(0.1)
            self.assertEqual(fake.reads[-1][1], 2)  # only what came after the last id
        finally:
            hana_server._CHAT.wechat = old
            post("/desktop", {})

    def test_wechat_without_reader_says_it_cannot_read_the_messages(self):
        old = hana_server._CHAT.wechat
        hana_server._CHAT.wechat = hana_chat.WeChatSource(None)
        NATIVE_HANDLERS["look"] = lambda cmd: {"ok": True, "app": "微信", "title": "张三"}
        try:
            post("/stuck", {"app": "微信", "bundle": WECHAT, "title": "", "id": "33", "documentKey": ""})
            post("/current", {"titles": ["张三"], "settled": True, "windowID": "33", "seq": self.seq()})
            key = get("/state")["place"]["key"]
            self.assertTrue(key.startswith("title:visible:"))
            self.assertTrue(self.say("说了啥").get("ok"))
            turn = wait_turn(key)
            self.assertEqual(turn.get("state"), "done", turn)
            prompt = FAKE.seen[-1].get("text")
            self.assertIn("这段聊天的消息没读到", prompt)
        finally:
            hana_server._CHAT.wechat = old
            post("/desktop", {})

    # ---- batch 2: files as pictures, big pictures smaller --------------------

    def test_dropped_document_pages_ride_along_as_pictures(self):
        NATIVE_HANDLERS["look"] = lambda cmd: {"ok": True, "app": "Safari", "title": "Example", "text": "页面上的字"}
        post("/stuck", {"app": "Safari", "bundle": "com.apple.Safari", "title": "Example", "id": "55", "documentKey": ""})
        key = "window:com.apple.Safari:55"
        calls = []
        old = hana_files.page_pictures

        def fake_pages(path, first=1, count=6):
            calls.append(path)
            return ["UEFHRTE=", "UEFHRTI="]

        hana_files.page_pictures = fake_pages
        try:
            self.assertTrue(self.say("看看这份文档", files=["/tmp/方案.pptx"]).get("ok"))
            turn = wait_turn(key)
            self.assertEqual(turn.get("state"), "done", turn)
            msg = FAKE.seen[-1]
            self.assertEqual(calls, ["/tmp/方案.pptx"])
            self.assertEqual(msg.get("images"), [{"mimeType": "image/jpeg", "data": "UEFHRTE="},
                                                 {"mimeType": "image/jpeg", "data": "UEFHRTI="}])
            self.assertIn("转成了前 2 页图片", msg.get("text"))
        finally:
            hana_files.page_pictures = old

    def test_big_picture_is_sent_as_a_smaller_copy(self):
        self.assertEqual(hana_files.light_base64("AAAA"), "AAAA")
        if not os.path.exists("/usr/bin/sips"):
            self.skipTest("no sips on this Mac")
        data = base64.b64encode(big_png()).decode("ascii")
        smaller = hana_files.light_base64(data)
        self.assertLess(len(smaller), len(data))
        self.assertEqual(base64.b64decode(smaller)[:2], b"\xff\xd8")  # a JPEG now


    # ---- batch 3: Tako's hands as app tools through the adapter -------------

    def test_tool_endpoint_answers_a_hand_and_requires_the_token(self):
        NATIVE_HANDLERS["windows"] = lambda cmd: {"ok": True, "windows": [
            {"id": 7, "app": "Safari", "title": "Example", "stuck": True}]}
        res = post("/tool", {"name": "list_windows", "args": {}})
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res["text"], "7｜Safari｜Example｜Tako 粘在这里")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request("http://127.0.0.1:%d/tool" % PORT, data=b"{}",
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            opener.open(req, timeout=5)
            self.fail("没有令牌也能调工具")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 403)

    def test_tool_window_defaults_to_the_conversations_window(self):
        key = "window:com.apple.Safari:99"
        with hana_server._LOCK:
            hana_server._SESSIONS["sessions"][key] = {"sessionId": "sess_probe", "sessionPath": "/uniq/one.jsonl",
                                                      "created": "", "lastUsed": ""}
        try:
            NATIVE_HANDLERS["look"] = lambda cmd: {"ok": True, "id": cmd.get("window"), "app": "Safari",
                                                   "title": "Example", "text": "页面上的字", "image": "QUJD"}
            res = post("/tool", {"name": "look_at_window", "args": {}, "sessionPath": "/uniq/one.jsonl"})
            self.assertTrue(res.get("ok"), res)
            self.assertIn("页面上的字", res["text"])
            self.assertEqual(res["images"], [{"mimeType": "image/jpeg", "data": "QUJD"}])
            self.assertEqual(NATIVE_LOG[-1].get("window"), "99")
            post("/tool", {"name": "look_at_window", "args": {"window": "3"}, "sessionPath": "/uniq/one.jsonl"})
            self.assertEqual(NATIVE_LOG[-1].get("window"), "3")
        finally:
            with hana_server._LOCK:
                hana_server._SESSIONS["sessions"].pop(key, None)

    def test_tool_api_file_is_written_for_the_app(self):
        with tempfile.TemporaryDirectory(prefix="tako-appdata-") as tmp:
            old = hana_server.APP_API_FILE
            hana_server.APP_API_FILE = pathlib.Path(tmp) / "app-data" / "tako" / "api.json"
            try:
                hana_server._write_api(12345)
                written = json.loads(hana_server.APP_API_FILE.read_text("utf-8"))
                self.assertEqual(written.get("port"), 12345)
                self.assertEqual(written.get("token"), hana_server._TOKEN)
                self.assertEqual(oct(hana_server.APP_API_FILE.stat().st_mode & 0o777), "0o600")
                bridge = json.loads((hana_server.BRIDGE / "api.json").read_text("utf-8"))
                self.assertEqual(bridge.get("port"), 12345)
            finally:
                hana_server.APP_API_FILE = old
                try:
                    (hana_server.BRIDGE / "api.json").unlink()
                except OSError:
                    pass


    # ---- batch 4: leading hint, arrivals, reminders, listen --------------------

    def wait_prompt(self, needle, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for m in FAKE.seen:
                if m.get("type") == "prompt" and needle in str(m.get("text") or ""):
                    return m
            time.sleep(0.1)
        return None

    def test_panel_page_shows_a_finished_turn_only_once(self):
        self.assertIn("the finished turn is already in the history just loaded", hana_server.PANEL_HTML)

    def test_tako_leading_line_tells_the_model_about_automation_and_notify(self):
        r = self.say("十分钟后叫我", )
        self.assertTrue(r.get("ok"))
        turn = wait_turn("desktop")
        self.assertEqual(turn.get("state"), "done")
        prompt = FAKE.seen[-1].get("text")
        self.assertIn("automation", prompt)
        self.assertIn("notify", prompt)
        self.assertIn("remind_at_arrival", prompt)
        self.assertIn("scheduleType", prompt)

    def test_arrival_item_fires_once_when_that_chat_is_confirmed(self):
        hana_server._ARRIVALS.items.clear()
        try:
            res = post("/tool", {"name": "remind_at_arrival", "args": {"chat": "张三", "text": "把合同发他"}})
            self.assertTrue(res.get("ok"), res)
            self.assertIn("id=w", res["text"])
            post("/stuck", {"app": "微信", "bundle": WECHAT, "title": "", "id": "77", "documentKey": ""})
            post("/current", {"titles": ["李四"], "settled": True, "windowID": "77", "seq": self.seq()})
            self.assertIsNone(self.wait_prompt("把合同发他", timeout=2))
            post("/current", {"titles": ["张三"], "settled": True, "windowID": "77", "seq": self.seq()})
            m = self.wait_prompt("把合同发他")
            self.assertIsNotNone(m)
            self.assertIn("（Tako 系统", m["text"])
            self.assertIn("张三", m["text"])
            # one shot: coming back to the same chat says nothing again
            before = len(FAKE.seen)
            post("/current", {"titles": ["李四"], "settled": True, "windowID": "77", "seq": self.seq()})
            post("/current", {"titles": ["张三"], "settled": True, "windowID": "77", "seq": self.seq()})
            time.sleep(1.0)
            self.assertEqual(len(FAKE.seen), before)
        finally:
            hana_server._ARRIVALS.items.clear()
            hana_server._ARRIVALS._save()
            post("/desktop", {})

    def test_an_app_window_arrival_fires_when_the_goo_is_stuck_to_it(self):
        hana_server._ARRIVALS.items.clear()
        try:
            res = post("/tool", {"name": "remind_at_arrival", "args": {"app": "Safari", "text": "看那份报价"}})
            self.assertTrue(res.get("ok"), res)
            post("/stuck", {"app": "Safari", "bundle": "com.apple.Safari", "title": "Example", "id": "55", "documentKey": ""})
            m = self.wait_prompt("看那份报价")
            self.assertIsNotNone(m)
            self.assertIn("Example", m["text"])
        finally:
            hana_server._ARRIVALS.items.clear()
            hana_server._ARRIVALS._save()
            post("/desktop", {})

    def test_a_system_reminder_naming_a_chat_comes_up_when_it_opens(self):
        with hana_server._LOCK:
            hana_server._SOURCES["reminders"] = []
            hana_server._SOURCES["fired"].clear()
        try:
            res = post("/ladder/sources", {"access": "connected", "reminders": [
                {"id": "r1", "title": "找张三确认交期", "notes": ""}]})
            self.assertTrue(res.get("ok"))
            post("/stuck", {"app": "微信", "bundle": WECHAT, "title": "", "id": "78", "documentKey": ""})
            post("/current", {"titles": ["李四"], "settled": True, "windowID": "78", "seq": self.seq()})
            self.assertIsNone(self.wait_prompt("找张三确认交期", timeout=2))
            post("/current", {"titles": ["张三"], "settled": True, "windowID": "78", "seq": self.seq()})
            m = self.wait_prompt("找张三确认交期")
            self.assertIsNotNone(m)
            self.assertIn("提醒事项", m["text"])
        finally:
            with hana_server._LOCK:
                hana_server._SOURCES["reminders"] = []
                hana_server._SOURCES["fired"].clear()
            post("/desktop", {})

    def test_listen_pieces_arrive_and_become_words_through_the_adapter(self):
        listening = hana_server._LISTEN
        listening.transcribe = lambda path: {"text": "老师说的第一句", "model": "small"}
        NATIVE_HANDLERS["listenStart"] = lambda cmd: {"ok": True, "title": "线性代数 第3讲 - bilibili"}
        NATIVE_HANDLERS["listenStop"] = lambda cmd: {"ok": True, "flushed": True}
        try:
            res = post("/tool", {"name": "listen", "args": {"action": "start", "window": "42"}})
            self.assertTrue(res.get("ok"), res)
            self.assertIn("开始听了", res["text"])
            hana_server._LISTEN.folder.mkdir(parents=True, exist_ok=True)
            piece = hana_server._LISTEN.folder / "piece1.f32"
            piece.write_bytes(b"\x00" * 32)
            post("/listen/piece", {"path": str(piece)})
            deadline = time.time() + 5
            while time.time() < deadline and not listening.lecture["heard"]:
                time.sleep(0.05)
            res = post("/tool", {"name": "listen", "args": {"action": "read"}})
            self.assertIn("老师说的第一句", res["text"])
            res = post("/tool", {"name": "listen", "args": {"action": "stop"}})
            self.assertTrue(res.get("ok"), res)
            self.assertIn("听完了", res["text"])
        finally:
            listening.lecture = None
            listening.transcribe = None



def big_png(width=800, height=800):
    """A picture with far more detail than a screenshot: bigger than the 400 KB a picture may be sent as."""
    jitter = os.urandom(width * 3)
    rows = b"".join(b"\x00" + bytes(((x * 3 + y * 5 + jitter[x * 3 + c]) & 255) for x in range(width) for c in range(3))
                  for y in range(height))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b"")


if __name__ == "__main__":
    unittest.main(verbosity=2)
