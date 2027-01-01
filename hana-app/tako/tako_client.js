// Tako's side of the App `tako`: find the adapter's local endpoint, call one tool, shape what comes back.
// Pure Node built-ins here; the host's fetch (sdk.network.fetch) is passed in from index.js.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export function apiFiles(dataDir) {
  const out = [];
  if (typeof dataDir === "string" && dataDir) out.push(path.join(dataDir, "api.json"));
  out.push(path.join(os.homedir(), "Library", "Application Support", "Tako", "hana-bridge", "api.json"));
  return out;
}

/** {port, token} written by Tako's adapter on every start, or null when Tako is not running. */
export function readApi(dataDir) {
  for (const file of apiFiles(dataDir)) {
    try {
      const raw = JSON.parse(fs.readFileSync(file, "utf8"));
      const port = Number(raw && raw.port);
      const token = raw && typeof raw.token === "string" ? raw.token : "";
      if (Number.isInteger(port) && port > 0 && port < 65536 && token) return { port, token };
    } catch {
      // missing, unreadable or half-written: try the next place
    }
  }
  return null;
}

function shortError(err) {
  if (!err) return "没有说原因";
  const text = String(err.message || err.code || err);
  return text.length > 160 ? text.slice(0, 160) + "…" : text;
}

/**
 * One tool call. Never throws: everything comes back as {ok, text} so the model can read it.
 * `timeoutMs` travels to the host's checked outbound fetch; the adapter itself has its own bounds.
 */
export async function callTako(options) {
  const fetchImpl = options && options.fetchImpl;
  const api = readApi(options && options.dataDir);
  if (!api) {
    return { ok: false, offline: true, text: "Tako 没在运行，或者还没把它这次的接口准备好。请主人在桌面上打开 Tako。" };
  }
  if (typeof fetchImpl !== "function") {
    return { ok: false, text: "这一步出错了（没有网络通道），没有做成。" };
  }
  let response;
  try {
    response = await fetchImpl("http://127.0.0.1:" + api.port + "/tool", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Tako-Token": api.token },
      body: JSON.stringify({
        name: options.name,
        args: options.args || {},
        sessionPath: typeof options.sessionPath === "string" ? options.sessionPath : "",
      }),
      timeoutMs: options.timeoutMs || 60000,
    });
  } catch (err) {
    return { ok: false, offline: true, text: "没连上 Tako（它可能刚关掉或正在重启：" + shortError(err) + "）。稍后再试一次；还是不行就告诉主人 Tako 没在运行。" };
  }
  if (!response || !response.ok) {
    const status = response && response.status ? response.status : "错误";
    return { ok: false, text: "Tako 的接口回了 " + status + "，这次没做成。" };
  }
  let data;
  try {
    data = await response.json();
  } catch {
    return { ok: false, text: "Tako 的接口回答看不懂，这次没做成。" };
  }
  if (!data || typeof data !== "object") {
    return { ok: false, text: "Tako 的接口回答看不懂，这次没做成。" };
  }
  const out = { ok: data.ok === true, text: typeof data.text === "string" ? data.text : "" };
  if (Array.isArray(data.images)) {
    out.images = data.images.filter((img) => img && typeof img.data === "string" && img.data);
  }
  if (typeof data.needs === "string" && data.needs) out.needs = data.needs;
  if (Array.isArray(data.remaining)) out.remaining = data.remaining;
  if (Array.isArray(data.done)) out.done = data.done;
  return out;
}

/** Tool result content: one text, then each picture as an image block the model actually sees. */
export function toContent(text, images) {
  const content = [{ type: "text", text: String(text || "") }];
  for (const img of images || []) {
    if (!img || typeof img.data !== "string" || !img.data) continue;
    content.push({ type: "image", mimeType: img.mimeType || "image/jpeg", data: img.data });
  }
  return content;
}

/** JSON with object keys sorted, so the same call always has the same signature. */
export function stableKey(value) {
  if (Array.isArray(value)) return "[" + value.map(stableKey).join(",") + "]";
  if (value && typeof value === "object") {
    return "{" + Object.keys(value).sort().map((key) => JSON.stringify(key) + ":" + stableKey(value[key])).join(",") + "}";
  }
  return JSON.stringify(value === undefined ? null : value);
}

/**
 * Remembers how a call failed before. The same thing failing the same way twice adds one line:
 * stop trying it, take another way or say plainly what is still missing.
 */
export function failureTracker(limit = 300) {
  const seen = new Map();
  return {
    note(baseKey, ok, errorText) {
      if (ok) {
        seen.delete(baseKey);
        return "";
      }
      const sig = String(errorText || "");
      const before = seen.get(baseKey);
      if (before && before.sig === sig) {
        before.count += 1;
        return before.count >= 2 ? "（同一件事已经用同样的办法失败两次，别再试了：换条路，或把其余做完并如实说明还差什么。）" : "";
      }
      seen.delete(baseKey);
      seen.set(baseKey, { sig, count: 1 });
      if (seen.size > limit) seen.delete(seen.keys().next().value);
      return "";
    },
  };
}
