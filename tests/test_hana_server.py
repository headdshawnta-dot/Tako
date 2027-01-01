"""hana_server against a fake HanaAgent and a fake native app. Run: python3 tests/test_hana_server.py.

Nothing real is touched: TAKO_HOME points at a temp folder, the HanaAgent
server is tests/test_hanako_link.py's fake, and the native side is played by
this test through /native/next and /native/result.
"""
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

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
from http.server import ThreadingHTTPServer  # noqa: E402

TOKEN = "tok1"


def setUpModule():
    hana_server._TOKEN = TOKEN
    global SERVER, PORT
    SERVER = ThreadingHTTPServer(("127.0.0.1", 0), hana_server.Handler)
    PORT = SERVER.server_address[1]
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()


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


class HanaServerTest(unittest.TestCase):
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

        def native():
            # play the native app: pick the look command up and answer it
            cmd = get("/native/next")
            look_calls.append(cmd)
            post("/native/result", {"id": cmd["id"], "result": {
                "ok": True, "app": "Safari", "title": "Example",
                "text": "页面上的字", "elements": "[0] AXButton 「发送」 (1,2,3,4)", "image": "AAAA"}})

        t = threading.Thread(target=native, daemon=True)
        t.start()
        r = post("/panel-say", {"text": "这个窗口在说什么", "key": key,
                                "files": ["/tmp/a.pdf"], "points": [{"n": 1, "kind": "按钮", "name": "发送", "at": [1, 2, 3, 4]}]})
        self.assertTrue(r.get("ok"), r)
        t.join(20)
        self.assertEqual(look_calls[0].get("command"), "look")
        self.assertEqual(look_calls[0].get("window"), "42")

        deadline = time.time() + 20
        turn = None
        while time.time() < deadline:
            snap = get("/state")
            turn = (snap.get("turns") or {}).get(key)
            if turn and turn.get("state") in ("done", "failed"):
                break
            time.sleep(0.2)
        self.assertIsNotNone(turn)
        self.assertEqual(turn.get("state"), "done", turn)
        self.assertEqual(turn.get("reply"), "收到，我看看。")
        self.assertEqual(turn.get("error"), None)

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
        sessions = json.loads((hana_server.BRIDGE / "sessions.json").read_text("utf-8"))["sessions"]
        self.assertEqual(sessions[key]["sessionId"], "sess_made")

        hist = get("/history?key=" + urllib.parse.quote(key))
        self.assertTrue(hist.get("ok"))
        self.assertEqual([m["role"] for m in hist["messages"]], ["user", "assistant"])
        self.assertEqual(hist["messages"][1]["text"], "在。")


if __name__ == "__main__":
    unittest.main(verbosity=2)
