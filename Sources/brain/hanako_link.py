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
import threading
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


def _http_json(url, token, timeout=10.0, payload=None):
    """GET (payload None) or POST JSON 到本机 HanaAgent 服务。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers = {"Authorization": "Bearer " + token}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def list_sessions(info_path=None):
    """GET /api/sessions，筛成列表；失败抛 LinkError。"""
    port, token = _server_info(info_path)
    try:
        items = _http_json("http://127.0.0.1:%d/api/sessions" % port, token)
    except Exception as exc:
        raise LinkError("读不到 HanaAgent 的会话列表：%s" % (exc,)) from exc
    if isinstance(items, dict):
        items = items.get("sessions")
    return items if isinstance(items, list) else []


def create_session(agent_id=HANAKO_AGENT, cwd=None, info_path=None):
    """POST /api/sessions/new 新建会话，返回 {"sessionId", "sessionPath"}。"""
    port, token = _server_info(info_path)
    payload = {"agentId": agent_id}
    if cwd:
        payload["cwd"] = cwd
    try:
        res = _http_json("http://127.0.0.1:%d/api/sessions/new" % port, token, timeout=20.0, payload=payload)
    except Exception as exc:
        raise LinkError("新建会话失败：%s" % (exc,)) from exc
    if not isinstance(res, dict) or not res.get("sessionId") or not res.get("path"):
        raise LinkError("新建会话没返回会话 id：%s" % (str(res)[:200],))
    return {"sessionId": res["sessionId"], "sessionPath": res["path"], "agentId": res.get("agentId")}


def fetch_messages(session_id, session_path, limit=30, info_path=None):
    """GET /api/sessions/messages：会话里已经存下的对话。"""
    port, token = _server_info(info_path)
    qs = urllib.parse.urlencode({"sessionId": session_id, "path": session_path, "limit": int(limit)})
    try:
        res = _http_json("http://127.0.0.1:%d/api/sessions/messages?%s" % (port, qs), token, timeout=15.0)
    except Exception as exc:
        raise LinkError("读不到会话记录：%s" % (exc,)) from exc
    return res if isinstance(res, dict) else {"messages": []}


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
        self._send_lock = threading.Lock()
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
        with self._send_lock:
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


class TurnHandle:
    """一轮进行中时，从别的线程往同一条 WS 加话（interject）或叫停（abort）。"""

    def __init__(self, session_id, session_path):
        self.session_id = session_id
        self.session_path = session_path
        self.ws = None
        self.stream_id = None
        self.aborted = False

    def bind(self, ws):
        self.ws = ws

    def _send(self, message):
        ws = self.ws
        if ws is None:
            return False
        try:
            ws.send_text(json.dumps(message, ensure_ascii=False))
            return True
        except Exception:
            return False

    def interject(self, text, images=None, client_message_id=None):
        message = {
            "type": "interject",
            "clientMessageId": client_message_id or ("tako-%s" % uuid.uuid4().hex),
            "text": text,
            "sessionId": self.session_id,
        }
        if self.session_path:
            message["sessionPath"] = self.session_path
        if images:
            message["images"] = images
        return self._send(message)

    def abort(self):
        if self.aborted:
            return False
        self.aborted = True
        message = {"type": "abort", "sessionId": self.session_id}
        if self.session_path:
            message["sessionPath"] = self.session_path
        if self.stream_id:
            message["streamId"] = self.stream_id
        return self._send(message)


def run_turn(text, session_id, session_path=None, images=None, client_message_id=None,
             info_path=None, wait=600.0, on_event=None, handle=None):
    """把一句话送进一个 HanaAgent 会话，跟着这一轮直到它停下。

    返回 {"ok": True, "reply": ..., "aborted": bool} 或 {"ok": False, "error": ...}。
    on_event(m) 收这一轮每次事件（已按会话过滤）；handle 给了就把同一条连接交给调用者，
    让它能在流中追加或叫停。
    """
    text = (text or "").strip()
    if not text and not images:
        return {"ok": False, "error": "空消息"}
    try:
        port, token = _server_info(info_path)
    except LinkError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        ws = _WS(port, token)
    except Exception as exc:
        return {"ok": False, "error": "连不上 HanaAgent：%s" % (exc,)}
    if handle is not None:
        handle.bind(ws)
    client_message_id = client_message_id or ("tako-%s" % uuid.uuid4().hex)
    reply = []
    try:
        message = {"type": "prompt", "clientMessageId": client_message_id, "text": text, "sessionId": session_id}
        if session_path:
            message["sessionPath"] = session_path
        if images:
            message["images"] = images
        ws.send_text(json.dumps(message, ensure_ascii=False))
        deadline = time.time() + wait
        stream_ids = set()
        echo = False
        ended_at = None
        aborted = False
        quiet = 1.2  # after a stream ends: how long to wait for another stream before calling it done
        while True:
            now = time.time()
            if ended_at is not None and now - ended_at >= quiet:
                break
            left = deadline - now
            if left <= 0:
                return {"ok": False, "error": "等了太久，Hanako 没收下这句" if not echo else "等了太久，Hanako 还没回完"}
            ws.sock.settimeout(min(max(left, 0.05), 0.5))
            try:
                m = ws.recv_json()
            except socket.timeout:
                continue
            except (LinkError, OSError):
                if echo:
                    break
                return {"ok": False, "error": "连接被断开了"}
            if m is None:
                if echo:
                    break
                return {"ok": False, "error": "连接被断开了"}
            if not isinstance(m, dict):
                continue
            msg_path = m.get("sessionPath")
            if msg_path and session_path and msg_path != session_path:
                continue
            msg_sid = m.get("sessionId")
            if msg_sid and msg_sid != session_id:
                continue
            t = m.get("type")
            if not echo:
                if t == "error":
                    return {"ok": False, "error": m.get("message") or "HanaAgent 返回了错误"}
                if t == "session_user_message" and m.get("clientMessageId") == client_message_id:
                    echo = True
                    sid = m.get("streamId")
                    if sid:
                        stream_ids.add(sid)
                        if handle is not None and not handle.stream_id:
                            handle.stream_id = sid
                    if on_event:
                        on_event(m)
                continue
            ev_stream = m.get("streamId")
            if t == "status":
                if ev_stream:
                    stream_ids.add(ev_stream)
                    if handle is not None and not handle.stream_id:
                        handle.stream_id = ev_stream
                if m.get("isStreaming") is True:
                    ended_at = None
            elif t in ("text_delta", "thinking_delta", "tool_start", "tool_end", "mood_text", "card_text"):
                ended_at = None
            if t == "error":
                if on_event:
                    on_event(m)
                return {"ok": False, "error": m.get("message") or "HanaAgent 返回了错误", "reply": "".join(reply).strip()}
            if t == "text_delta":
                reply.append(m.get("delta") or "")
            elif t == "stream_turn_end":
                if m.get("aborted"):
                    aborted = True
                ended_at = time.time()
            if on_event:
                on_event(m)
        return {"ok": True, "reply": "".join(reply).strip(), "aborted": aborted}
    finally:
        if handle is not None and handle.ws is ws:
            handle.ws = None
        ws.close()


def abort(session_id, session_path, stream_id=None, info_path=None, wait=5.0):
    """从一条新连接叫停正在跑的轮次，等 HanaAgent 的 abort_result。"""
    try:
        port, token = _server_info(info_path)
        ws = _WS(port, token)
    except Exception as exc:
        return {"ok": False, "error": "连不上 HanaAgent：%s" % (exc,)}
    try:
        message = {"type": "abort", "sessionId": session_id}
        if session_path:
            message["sessionPath"] = session_path
        if stream_id:
            message["streamId"] = stream_id
        ws.send_text(json.dumps(message, ensure_ascii=False))
        deadline = time.time() + wait
        while time.time() < deadline:
            ws.sock.settimeout(min(max(deadline - time.time(), 0.05), 1.0))
            try:
                m = ws.recv_json()
            except socket.timeout:
                continue
            if not isinstance(m, dict):
                continue
            if m.get("sessionPath") and session_path and m.get("sessionPath") != session_path:
                continue
            if m.get("type") == "abort_result":
                return {"ok": m.get("status") in ("accepted", "already_stopped"), "status": m.get("status")}
        return {"ok": False, "error": "HanaAgent 没有回应停止"}
    finally:
        ws.close()


def deliver(text, pinned=None, info_path=None, wait=600.0):
    """把一句话送进 Hanako 的会话，等这一轮跑完，把她的回复文字带回来。

    返回 {"ok": True, "sessionId": ..., "reply": "..."} 或 {"ok": False, "error": "..."}。
    """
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
    result = run_turn(text, session_id, session_path, info_path=info_path, wait=wait)
    result["sessionId"] = session_id
    return result
