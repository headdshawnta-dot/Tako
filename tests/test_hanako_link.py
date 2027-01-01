"""面板留言交给 Hanako 会话的线（hanako_link）。Run: python3 tests/test_hanako_link.py.

A fake HanaAgent server on 127.0.0.1 plays both GET /api/sessions and the /ws
prompt stream, so nothing real is touched.
"""
import base64
import hashlib
import json
import os
import pathlib
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "Sources/brain"))
import hanako_link  # noqa: E402

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
SESSIONS = [
    {"sessionId": "sess_other", "path": "/x/agents/ming/sessions/a.jsonl", "modified": "2027-01-01T10:00:00Z", "agentId": "ming"},
    {"sessionId": "sess_old", "path": "/x/agents/hanako/sessions/old.jsonl", "modified": "2026-12-30T10:00:00Z", "agentId": "hanako"},
    {"sessionId": "sess_new", "path": "/x/agents/hanako/sessions/new.jsonl", "modified": "2027-01-01T11:00:00Z", "agentId": "hanako"},
]


def ws_frame(text):
    data = text.encode("utf-8")
    head = bytearray([0x81])
    if len(data) < 126:
        head.append(len(data))
    else:
        head.append(126)
        head += struct.pack("!H", len(data))
    return bytes(head) + data


def read_client_frame(conn):
    def rd(n):
        buf = b""
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf += chunk
        return buf

    b = rd(2)
    ln = b[1] & 0x7F
    if ln == 126:
        ln = struct.unpack("!H", rd(2))[0]
    elif ln == 127:
        ln = struct.unpack("!Q", rd(8))[0]
    mask = rd(4)
    payload = rd(ln)
    return bytes(c ^ mask[i & 3] for i, c in enumerate(payload)).decode("utf-8")


class FakeHanaAgent:
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.seen = []
        self.mode = "ok"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn):
        try:
            req = b""
            while b"\r\n\r\n" not in req:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                req += chunk
            head = req.decode("latin1")
            target = head.split("\r\n")[0].split()[1]
            if target.startswith("/api/sessions"):
                body = json.dumps(SESSIONS).encode()
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                             + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
                return
            if not target.startswith("/ws") or "token=tok" not in target:
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            key = ""
            for line in head.split("\r\n"):
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
            accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          "Sec-WebSocket-Accept: " + accept + "\r\n\r\n").encode())
            msg = json.loads(read_client_frame(conn))
            self.seen.append(msg)
            path = msg.get("sessionPath")
            if self.mode == "error":
                conn.sendall(ws_frame(json.dumps({"type": "error", "message": "正在回上一句", "sessionPath": path})))
                return
            stream = "s_new"
            ev = lambda o: conn.sendall(ws_frame(json.dumps(dict(o, sessionPath=path, sessionId=msg["sessionId"], streamId=stream))))
            # What an earlier turn of the same session still had in flight: not ours.
            conn.sendall(ws_frame(json.dumps({"type": "text_delta", "delta": "旧", "sessionPath": path, "streamId": "s_old"})))
            conn.sendall(ws_frame(json.dumps({"type": "stream_turn_end", "sessionPath": path, "streamId": "s_old"})))
            ev({"type": "session_user_message", "clientMessageId": msg["clientMessageId"], "message": {"text": msg["text"]}})
            ev({"type": "status", "isStreaming": True})
            ev({"type": "thinking_start"})
            ev({"type": "text_delta", "delta": "收到"})
            ev({"type": "text_delta", "delta": "，我看看。"})
            conn.sendall(ws_frame(json.dumps({"type": "text_delta", "delta": "别人的", "sessionPath": "/x/other.jsonl", "streamId": stream})))
            ev({"type": "stream_turn_end"})
            time.sleep(0.2)
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def close(self):
        self.sock.close()


class HanakoLinkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fake = FakeHanaAgent()
        cls.info = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump({"port": cls.fake.port, "token": "tok"}, cls.info)
        cls.info.close()

    @classmethod
    def tearDownClass(cls):
        cls.fake.close()
        os.unlink(cls.info.name)

    def test_deliver_picks_hanako_latest_session_and_returns_her_reply(self):
        self.fake.mode = "ok"
        result = hanako_link.deliver("面板里的一句", info_path=self.info.name, wait=20)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result.get("reply"), "收到，我看看。")
        self.assertEqual(result.get("sessionId"), "sess_new")
        msg = self.fake.seen[-1]
        self.assertEqual(msg["type"], "prompt")
        self.assertEqual(msg["text"], "面板里的一句")
        self.assertEqual(msg["sessionId"], "sess_new")
        self.assertTrue(msg.get("clientMessageId"))

    def test_error_from_hanaagent_is_reported(self):
        self.fake.mode = "error"
        result = hanako_link.deliver("再一句", info_path=self.info.name, wait=20)
        self.assertFalse(result.get("ok"))
        self.assertEqual(result.get("error"), "正在回上一句")

    def test_empty_text_is_refused(self):
        self.assertFalse(hanako_link.deliver("   ", info_path=self.info.name).get("ok"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
