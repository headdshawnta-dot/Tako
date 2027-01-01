#!/usr/bin/env python3
"""Hanako brain for Tako's native body (first cut).

The native app (Swift) starts this script with `--with-app`, reads one line
from stdout that starts with http://127.0.0.1: and then talks to it:

  GET  /                the panel page
  GET  /native/next     long poll (hold up to 20s, answer {} when empty)
  POST /native/result   {"id": ..., "result": {...}}
  POST /native/current  {"id": ...}
  POST /stuck           {"app","bundle","title","id","documentKey"}
  POST /watching        {"on": bool}
  POST /desktop         {}

Commands come from Hanako through a file bridge (no sockets needed on her
side): drop a JSON file into <bridge>/requests/, the native posts the result
into <bridge>/results/<id>.json.  The bridge lives under Tako's own home:

  ~/Library/Application Support/Tako/hana-bridge/
      requests/   Hanako -> native   {"id": "...", "command": "look", ...}
      inflight/   picked up, waiting for the result
      results/    native -> Hanako   {"id": "...", "result": {...}}
      panel/      what was typed in the panel
      state.json  the last window it stuck to / watching flag
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import hanako_link

BASE = Path(os.environ.get("TAKO_HOME") or (Path.home() / "Library/Application Support/Tako"))
BRIDGE = BASE / "hana-bridge"
REQ_DIR = BRIDGE / "requests"
INFLIGHT_DIR = BRIDGE / "inflight"
RESULT_DIR = BRIDGE / "results"
PANEL_DIR = BRIDGE / "panel"
STATE_FILE = BRIDGE / "state.json"

for d in (REQ_DIR, INFLIGHT_DIR, RESULT_DIR, PANEL_DIR):
    d.mkdir(parents=True, exist_ok=True)

DELIVERY_LOCK = threading.Lock()
DELIVERY = {"state": "idle", "at": None, "error": None, "reply": None}

_LOCK = threading.Lock()
_STATE = {"stuck": None, "watching": False, "updated": None}
if STATE_FILE.exists():
    try:
        _STATE.update(json.loads(STATE_FILE.read_text("utf-8")))
    except Exception:
        pass


def _save_state() -> None:
    try:
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_STATE, ensure_ascii=False), "utf-8")
        os.replace(tmp, STATE_FILE)
    except Exception:
        pass


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _pinned_session():
    try:
        cfg = json.loads((BRIDGE / "config.json").read_text("utf-8"))
        v = str(cfg.get("hanako_session_id") or "").strip()
        return v or None
    except Exception:
        return None


def _deliver(text: str) -> None:
    """面板里留下的话交给 Hanako 的会话，一条一条来。"""
    with DELIVERY_LOCK:
        with _LOCK:
            DELIVERY.update(state="sending", at=_now(), error=None, reply=None)
        result = hanako_link.deliver(text, pinned=_pinned_session())
        with _LOCK:
            if result.get("ok"):
                DELIVERY.update(state="done", at=_now(), error=None,
                                reply=(result.get("reply") or "")[:2000])
            else:
                DELIVERY.update(state="failed", at=_now(), error=result.get("error") or "没送到", reply=None)


def _atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, path)


def _take_request():
    """Oldest request file, moved to inflight. Returns the parsed dict or None."""
    with _LOCK:
        files = sorted(p for p in REQ_DIR.iterdir() if p.suffix == ".json" and not p.name.startswith("."))
        if not files:
            return None
        src = files[0]
        dst = INFLIGHT_DIR / src.name
        try:
            os.replace(src, dst)
        except FileNotFoundError:
            return None
    try:
        cmd = json.loads(dst.read_text("utf-8"))
    except Exception:
        dst.rename(INFLIGHT_DIR / (dst.name + ".bad"))
        return None
    if not isinstance(cmd, dict) or not cmd.get("id") or not cmd.get("command"):
        dst.rename(INFLIGHT_DIR / (dst.name + ".bad"))
        return None
    return cmd


PANEL_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>Hanako</title>
<style>
  :root { color-scheme: light dark; }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 18px 18px 14px; font: 14px/1.55 -apple-system, "PingFang SC", sans-serif;
         background: #f6f3ec; color: #2b2622; min-height: 100vh; display: flex; flex-direction: column; gap: 10px; }
  @media (prefers-color-scheme: dark) { body { background: #1c1a17; color: #ece5d8; } textarea { background: #26231f; color: #ece5d8; border-color: #3a352e } button { background: #3a352e; color: #ece5d8 } .hint { color: #9c9488 } .pill { background: #2e2a24 } }
  header { display: flex; align-items: baseline; gap: 10px; }
  h1 { font-size: 17px; margin: 0; font-weight: 600; letter-spacing: .02em; }
  .pill { font-size: 12px; padding: 2px 9px; border-radius: 99px; background: #e8e1d2; color: #6d6354; }
  .where { font-size: 13px; color: #6d6354; min-height: 20px; }
  textarea { flex: 1; width: 100%; resize: none; border: 1px solid #d5cdbd; border-radius: 10px; padding: 10px 12px;
             font: inherit; outline: none; }
  .row { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
  button { border: 0; border-radius: 8px; padding: 7px 16px; font: inherit; background: #2b2622; color: #f6f3ec; cursor: pointer; }
  .hint { font-size: 12px; color: #8b8275; }
</style>
</head>
<body>
  <div id="card" style="display:flex;flex-direction:column;gap:10px;flex:1">
  <header><h1>Hanako</h1><span class="pill" id="pill">等待</span></header>
  <div class="where" id="where">还没贴到窗口上</div>
  <textarea id="say" autofocus placeholder="对 Hanako 说句话…（会先存下，等 Hanako 下一轮过来读）"></textarea>
  <div class="row">
    <span class="hint" id="hint"></span>
    <button id="send">留下</button>
  </div>
  </div>
<script>
  // The native app calls these after load; the minimal panel answers what matters (open/close) and stubs the rest.
  function talk(msg) { try { window.webkit.messageHandlers.goo.postMessage(msg); } catch (e) {} }
  function tellRegion() {
    const h = Math.max(document.documentElement.scrollHeight, document.body.scrollHeight);
    talk({region: [0, 0, window.innerWidth, h]});
  }
  function setWidth() {} function setCanMove() {} function setCanRead() {}
  function setOrigin() {} function openFresh() {}
  function folderChosen() {} function sayFromKey() {} function setFilePermissionNeeded() {}
  function setOpen(open) {
    const card = document.getElementById('card');
    if (card) { card.style.display = open ? 'flex' : 'none'; }
    talk({open: !!open});
  }
  function stateText(s) {
    var p = document.getElementById('pill'), w = document.getElementById('where');
    if (!s) return;
    if (s.stuck && s.stuck.app) {
      p.textContent = '贴住了';
      w.textContent = s.stuck.app + (s.stuck.title ? ' · ' + s.stuck.title : '');
    } else { p.textContent = '等待'; w.textContent = '还没贴到窗口上'; }
  }
  var seenDelivery = null;
  function deliveryLine(d) {
    var hint = document.getElementById('hint');
    if (!d || !d.at || d.at === seenDelivery) return;
    seenDelivery = d.at;
    if (d.state === 'sending') hint.textContent = 'Hanako 正在回…';
    else if (d.state === 'failed') hint.textContent = '没送到 Hanako：' + (d.error || '');
    else if (d.state === 'done') hint.textContent = d.reply ? 'Hanako：' + String(d.reply).slice(0, 200) : 'Hanako 回完了。';
  }
  async function tick() {
    try { const s = await (await fetch('state')).json(); stateText(s); deliveryLine(s.delivery); } catch (e) {}
    tellRegion();
    setTimeout(tick, 1500);
  }
  tick();
  window.addEventListener('resize', tellRegion);
  document.getElementById('send').onclick = async function () {
    const el = document.getElementById('say'), text = el.value.trim();
    if (!text) return;
    const hint = document.getElementById('hint');
    try {
      const r = await fetch('panel-say', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                          body: JSON.stringify({text})});
      if (r.ok) { hint.textContent = '已交给 Hanako。'; el.value = ''; }
      else { hint.textContent = '没送出去，再试一次。'; }
    } catch (e) { hint.textContent = '没送出去，再试一次。'; }
  };
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep the app's error file quiet
        return

    # -- helpers ---------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            raw = self.rfile.read(n)
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    # -- GET -------------------------------------------------------------
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, PANEL_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/state":
            with _LOCK:
                snap = dict(_STATE)
                snap["delivery"] = dict(DELIVERY)
            snap["pending"] = len([p for p in REQ_DIR.iterdir() if p.suffix == ".json"])
            self._json(snap)
            return
        if path == "/native/next":
            deadline = time.time() + 20.0
            while True:
                cmd = _take_request()
                if cmd is not None:
                    self._json(cmd)
                    return
                if time.time() >= deadline:
                    self._json({})
                    return
                time.sleep(0.2)
        if path == "/":
            self._json({"ok": True})
            return
        self._json({"ok": False, "error": "not found"}, 404)

    # -- POST ------------------------------------------------------------
    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        body = self._body()
        if path == "/native/result":
            rid = body.get("id")
            if rid:
                _atomic_write(RESULT_DIR / f"{rid}.json", body)
            self._json({"ok": True})
            return
        if path == "/native/current":
            self._json({"ok": True})
            return
        if path == "/stuck":
            with _LOCK:
                _STATE["stuck"] = {k: body.get(k) for k in ("app", "bundle", "title", "id", "documentKey")}
                _STATE["updated"] = _now()
            _save_state()
            self._json({"ok": True})
            return
        if path == "/watching":
            with _LOCK:
                _STATE["watching"] = bool(body.get("on"))
                _STATE["updated"] = _now()
            _save_state()
            self._json({"ok": True})
            return
        if path in ("/desktop", "/ask", "/ladder/next", "/ladder/sources", "/listen/ended", "/conversation/open"):
            if path == "/ask":
                text = (body.get("text") or "").strip()
                if text:
                    _atomic_write(PANEL_DIR / f"{int(time.time() * 1000)}.json", {"text": text, "via": "ask", "at": _now()})
                    threading.Thread(target=_deliver, args=(text,), daemon=True).start()
            self._json({"ok": True})
            return
        if path == "/panel-say":
            text = (body.get("text") or "").strip()
            if not text:
                self._json({"ok": False, "error": "empty"}, 400)
                return
            _atomic_write(PANEL_DIR / f"{int(time.time() * 1000)}.json", {"text": text, "via": "panel", "at": _now()})
            threading.Thread(target=_deliver, args=(text,), daemon=True).start()
            self._json({"ok": True})
            return
        # the rest of Tako's brain is not here: say no politely instead of 404 HTML
        self._json({"ok": False, "error": "not implemented"}, 200)


def main() -> int:
    args = sys.argv[1:]
    token = secrets.token_hex(8)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    print(f"http://127.0.0.1:{port}/?t={token}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
