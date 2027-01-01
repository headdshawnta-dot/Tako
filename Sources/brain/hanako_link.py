#!/usr/bin/env python3
"""Tako 面板留言 → Hanako 的 HanaAgent 会话。

HanaAgent 的本地服务只通过 WebSocket（/ws）收聊天输入：一帧
{"type": "prompt", "text": ..., "sessionId": ...} 就等于主人在那段会话里说了一句话。
地址与令牌在 ~/.hanako-cn/server-info.json（port、token）。

目标会话：hana-bridge/config.json 里 "hanako_session_id" 指定的优先；没有就取
GET /api/sessions 里 Hanako 最近改动的会话。
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import time
import urllib.parse
import urllib.request
import uuid

DEFAULT_INFO = os.path.join(os.path.expanduser("~"), ".hanako-cn", "server-info.json")
HANAKO_AGENT = "hanako"


class LinkError(Exception):
    pass


def _server_info(path=None):
    path = path or os.environ.get("HANA_SERVER_INFO") or DEFAULT_INFO
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:
        raise LinkError("读不到 HanaAgent 的服务信息") from exc
    port = int(data.get("port") or 0)
    token = str(data.get("token") or "")
    if not port or not token:
        raise LinkError("HanaAgent 服务信息缺少端口或令牌")
    return port, token


def _local_json(url, token, timeout=5.0):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _hanako_sessions(items):
    out = []
    for item in items:
        if not isinstance(item, dict) or not item.get("sessionId"):
            continue
        path = str(item.get("path") or "")
        if "/agents/hanako/sessions/" in path or str(item.get("agentId") or "") == HANAKO_AGENT:
            out.append(item)
    return out


def _pick_session(port, token, pinned=None):
    """Hanako 的会话 id 和路径；pinned 给了就先认它。"""
    try:
        items = _local_json("http://127.0.0.1:%d/api/sessions" % port, token)
    except Exception:
        items = None
    if isinstance(items, dict):
        items = items.get("sessions")
    if not isinstance(items, list):
        items = []
    if pinned:
        for s in items:
            if isinstance(s, dict) and s.get("sessionId") == pinned:
                return s.get("sessionId"), s.get("path")
        return pinned, None
    candidates = _hanako_sessions(items)
    if not candidates:
        raise LinkError("没有找到 Hanako 的会话")
    candidates.sort(key=lambda s: str(s.get("modified") or ""), reverse=True)
    best = candidates[0]
    return best.get("sessionId"), best.get("path")


class _WS:
    """够用就好的 WebSocket 客户端（RFC 6455，明文，只连本机）。"""

    def __init__(self, port, token, timeout=15.0):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = "/ws?token=" + urllib.parse.quote(token, safe="")
        req = (
            "GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\n"
            "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n"
            % (path, port, key)
        )
        self.sock.sendall(req.encode("ascii"))
        self._buf = b""
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                self.sock.close()
                raise LinkError("WebSocket 握手时断开")
            head += chunk
        head, rest = head.split(b"\r\n\r\n", 1)
        self._buf = rest
        first = head.split(b"\r\n", 1)[0].decode("latin1")
        parts = first.split()
        if len(parts) < 2 or parts[1] != "101":
            self.sock.close()
            raise LinkError("WebSocket 握手被拒：%s" % first)

    def _send_frame(self, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        header = bytearray([0x80 | opcode])
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", n)
        header += mask
        masked = bytes(c ^ mask[i & 3] for i, c in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send_text(self, text):
        self._send_frame(0x1, text.encode("utf-8"))

    def _read_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise LinkError("HanaAgent 的 WebSocket 断开了")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def recv_json(self):
        fragments = b""
        while True:
            b = self._read_exact(2)
            fin, opcode = bool(b[0] & 0x80), b[0] & 0x0F
            masked, ln = bool(b[1] & 0x80), b[1] & 0x7F
            if ln == 126:
                ln = struct.unpack("!H", self._read_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            payload = self._read_exact(ln)
            if mask:
                payload = bytes(c ^ mask[i & 3] for i, c in enumerate(payload))
            if opcode == 0x8:
                return None
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode not in (0x0, 0x1, 0x2):
                continue
            fragments += payload
            if not fin:
                continue
            try:
                return json.loads(fragments.decode("utf-8"))
            except Exception:
                fragments = b""
                return {"type": "_unparsed"}

    def close(self):
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


def deliver(text, pinned=None, info_path=None, wait=600.0):
    """把一句话送进 Hanako 的会话，等这一轮跑完，把她的回复文字带回来。

    返回 {"ok": True, "sessionId": ..., "reply": "..."} 或 {"ok": False, "error": "..."}。
    """
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "空消息"}
    try:
        port, token = _server_info(info_path)
    except LinkError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        session_id, session_path = _pick_session(port, token, pinned)
    except LinkError as exc:
        return {"ok": False, "error": str(exc)}
    if not session_id:
        return {"ok": False, "error": "没有找到 Hanako 的会话"}
    try:
        ws = _WS(port, token)
    except Exception as exc:
        return {"ok": False, "sessionId": session_id, "error": "连不上 HanaAgent：%s" % (exc,)}

    reply = []
    try:
        client_message_id = "tako-panel-%s" % uuid.uuid4().hex
        message = {
            "type": "prompt",
            "clientMessageId": client_message_id,
            "text": text,
            "sessionId": session_id,
        }
        if session_path:
            message["sessionPath"] = session_path
        ws.send_text(json.dumps(message, ensure_ascii=False))
        deadline = time.time() + wait
        # The same session may still be finishing an earlier turn: its events
        # arrive on this socket too. Wait for our own message to be echoed back
        # (session_user_message carries our clientMessageId and the new stream
        # id), and only count events of that stream from then on.
        stream_id = None
        while True:
            left = deadline - time.time()
            if left <= 0:
                return {"ok": False, "sessionId": session_id, "error": "等了太久，Hanako 没收下这句" if stream_id is None
                        else "等了太久，Hanako 还没回完"}
            ws.sock.settimeout(min(left, 5.0))
            try:
                m = ws.recv_json()
            except socket.timeout:
                continue
            if m is None:
                if stream_id is not None:
                    break
                return {"ok": False, "sessionId": session_id, "error": "连接被断开了"}
            if not isinstance(m, dict):
                continue
            msg_path = m.get("sessionPath")
            if msg_path and session_path and msg_path != session_path:
                continue
            msg_sid = m.get("sessionId")
            if msg_sid and msg_sid != session_id:
                continue
            t = m.get("type")
            if t == "error":
                return {"ok": False, "sessionId": session_id, "error": m.get("message") or "HanaAgent 返回了错误"}
            if stream_id is None:
                if t == "session_user_message" and m.get("clientMessageId") == client_message_id:
                    stream_id = m.get("streamId") or ""
                continue
            event_stream = m.get("streamId")
            if stream_id and event_stream and event_stream != stream_id:
                continue
            if t == "text_delta":
                reply.append(m.get("delta") or "")
            elif t == "stream_turn_end":
                break
            elif t == "status" and m.get("isStreaming") is False:
                break
        return {"ok": True, "sessionId": session_id, "reply": "".join(reply).strip()}
    finally:
        ws.close()
