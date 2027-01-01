// tako_client.js against a local stand-in for Tako's adapter. Run: node tests/test_tako_client.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";

import { callTako, failureTracker, readApi, stableKey, toContent } from "../hana-app/tako/tako_client.js";

const realHome = process.env.HOME;
const fakeHome = fs.mkdtempSync(path.join(os.tmpdir(), "tako-home-"));
process.env.HOME = fakeHome; // never read the real Tako bridge in a test
const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "tako-app-"));

const seen = [];
let answer = { ok: true, text: "42｜Safari｜Example", images: [{ mimeType: "image/jpeg", data: "QUJD" }] };
let status = 200;

const server = http.createServer((req, res) => {
  let raw = "";
  req.on("data", (chunk) => (raw += chunk));
  req.on("end", () => {
    const body = JSON.parse(raw || "{}");
    seen.push({ url: req.url, method: req.method, token: req.headers["x-tako-token"], body });
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(status === 200 ? JSON.stringify(answer) : JSON.stringify({ ok: false, error: "nope" }));
  });
});

await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const port = server.address().port;
fs.writeFileSync(path.join(dataDir, "api.json"), JSON.stringify({ port, token: "tok-search" }));

let ran = 0;
const ok = (name, fn) => {
  fn();
  ran += 1;
  console.log("  ok", name);
};
const okAsync = async (name, fn) => {
  await fn();
  ran += 1;
  console.log("  ok", name);
};

try {
  ok("readApi finds the port and token", () => {
    assert.deepEqual(readApi(dataDir), { port, token: "tok-search" });
  });

  await okAsync("callTako posts name, args and sessionPath with the token", async () => {
    const res = await callTako({ fetchImpl: fetch, dataDir, name: "list_windows", args: {}, sessionPath: "/x/s.jsonl" });
    assert.equal(res.ok, true);
    assert.equal(res.text, "42｜Safari｜Example");
    assert.deepEqual(res.images, [{ mimeType: "image/jpeg", data: "QUJD" }]);
    assert.equal(seen.at(-1).url, "/tool");
    assert.equal(seen.at(-1).method, "POST");
    assert.equal(seen.at(-1).token, "tok-search");
    assert.deepEqual(seen.at(-1).body, { name: "list_windows", args: {}, sessionPath: "/x/s.jsonl" });
  });

  await okAsync("needs, remaining and done survive the trip", async () => {
    answer = { ok: false, text: "点了第一下", needs: "要拍板", remaining: [{ action: "click", ref: 1 }], done: ["点了 第一下"] };
    const res = await callTako({ fetchImpl: fetch, dataDir, name: "operate_window", args: { steps: [] } });
    assert.equal(res.ok, false);
    assert.equal(res.needs, "要拍板");
    assert.deepEqual(res.remaining, [{ action: "click", ref: 1 }]);
    assert.deepEqual(res.done, ["点了 第一下"]);
    answer = { ok: true, text: "42｜Safari｜Example" };
  });

  await okAsync("a refused request is a fixed line, not a throw", async () => {
    status = 403;
    const res = await callTako({ fetchImpl: fetch, dataDir, name: "list_windows", args: {} });
    assert.equal(res.ok, false);
    assert.match(res.text, /403/);
    status = 200;
  });

  await okAsync("nothing listening comes back as Tako not running", async () => {
    const deadDir = fs.mkdtempSync(path.join(os.tmpdir(), "tako-app-dead-"));
    fs.writeFileSync(path.join(deadDir, "api.json"), JSON.stringify({ port: 9, token: "x" }));
    const res = await callTako({ fetchImpl: fetch, dataDir: deadDir, name: "list_windows", args: {} });
    assert.equal(res.ok, false);
    assert.equal(res.offline, true);
    assert.match(res.text, /没连上 Tako/);
    fs.rmSync(deadDir, { recursive: true, force: true });
  });

  await okAsync("no api.json anywhere means Tako is not running", async () => {
    const emptyDir = fs.mkdtempSync(path.join(os.tmpdir(), "tako-app-none-"));
    const res = await callTako({ fetchImpl: fetch, dataDir: emptyDir, name: "list_windows", args: {} });
    assert.equal(res.ok, false);
    assert.equal(res.offline, true);
    assert.match(res.text, /Tako 没在运行/);
    assert.equal(readApi(emptyDir), null);
    fs.rmSync(emptyDir, { recursive: true, force: true });
  });

  ok("toContent puts the picture as an image block after the text", () => {
    const content = toContent("看好了", [{ mimeType: "image/jpeg", data: "QUJD" }, { data: "" }]);
    assert.deepEqual(content, [
      { type: "text", text: "看好了" },
      { type: "image", mimeType: "image/jpeg", data: "QUJD" },
    ]);
    assert.deepEqual(toContent("只有字", []), [{ type: "text", text: "只有字" }]);
  });

  ok("stableKey does not care about key order", () => {
    assert.equal(stableKey({ b: 1, a: [2, { d: 4, c: 3 }] }), stableKey({ a: [2, { c: 3, d: 4 }], b: 1 }));
    assert.notEqual(stableKey({ a: 1 }), stableKey({ a: 2 }));
  });

  ok("failureTracker adds the do-not-retry line only on the second identical failure, and clears on success", () => {
    const tracker = failureTracker(10);
    assert.equal(tracker.note("k", false, "找不到窗口"), "");
    assert.match(tracker.note("k", false, "找不到窗口"), /别再试/);
    assert.match(tracker.note("k", false, "找不到窗口"), /别再试/);
    assert.equal(tracker.note("k", false, "另一个错误"), "");
    assert.equal(tracker.note("k", true, ""), "");
    assert.equal(tracker.note("k", false, "找不到窗口"), "");
  });

  console.log(`\n${ran} checks passed`);
} finally {
  server.close();
  process.env.HOME = realHome;
  fs.rmSync(dataDir, { recursive: true, force: true });
  fs.rmSync(fakeHome, { recursive: true, force: true });
}
