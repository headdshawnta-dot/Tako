// Tako's hands for any HanaAgent session.
// Seven tools, all ending in Tako's adapter (POST /tool on 127.0.0.1) and then in Tako's native hands.
// The floor stays in the native app: filling never sends, message-app Enter stays refused, a password field is refused.
import { defineApp } from "./sdk/app-contract/server-client.js";
import { callTako, failureTracker, stableKey, toContent } from "./tako_client.js";

export const name = "tako";

const WINDOW_ARG = {
  type: "string",
  description: "哪个窗口：应用名、标题里的字，或 list_windows 给的 id。不填就是 Tako 粘着的窗口（或这段对话所在的窗口）。",
};

const STEP_PROPERTIES = {
  action: { type: "string" },
  ref: { type: "integer" },
  text: { type: "string" },
  keys: { type: "string" },
  x: { type: "number" },
  y: { type: "number" },
  x2: { type: "number" },
  y2: { type: "number" },
  amount: { type: "number" },
  seconds: { type: "number" },
};

export default defineApp(async (sdk) => {
  await sdk.logger.info("tako loaded");

  const tracker = failureTracker();
  const fetchImpl = (url, init) => sdk.network.fetch(url, init);

  function cleanArgs(keys, args) {
    const out = {};
    for (const key of keys) {
      if (args && Object.prototype.hasOwnProperty.call(args, key) && args[key] !== undefined) out[key] = args[key];
    }
    return out;
  }

  function contextOf(args) {
    const context = args && args.context && typeof args.context === "object" ? args.context : {};
    return {
      sessionPath: typeof context.sessionPath === "string" ? context.sessionPath : "",
    };
  }

  function pack(toolName, sentArgs, sessionPath, data, prefix = "") {
    const ok = data.ok === true;
    let text = prefix + (data.text || (ok ? "好了。" : "这一步没做成。"));
    const note = tracker.note(toolName + "|" + sessionPath + "|" + stableKey(sentArgs), ok, data.text || "");
    if (note) text += "\n" + note;
    const result = { content: toContent(text, data.images) };
    if (!ok) result.isError = true;
    return result;
  }

  async function run(toolName, keys, raw, networkMs) {
    const args = raw || {};
    const { sessionPath } = contextOf(args);
    const sent = cleanArgs(keys, args);
    const data = await callTako({
      fetchImpl,
      dataDir: sdk.dataDir,
      name: toolName,
      args: sent,
      sessionPath,
      timeoutMs: networkMs,
    });
    return pack(toolName, sent, sessionPath, data);
  }

  await sdk.tools.register({
    name: "list_windows",
    description: "Tako 的手：列出主人现在打开的窗口（每行：窗口 id｜应用｜标题）。不确定事情在哪个窗口、要给 Tako 指定窗口时先看这个。",
    parameters: { type: "object", properties: {}, additionalProperties: false },
    sessionPermission: { readOnly: true },
    timeoutMs: 30000,
    execute: (raw) => run("list_windows", [], raw, 15000),
  });

  await sdk.tools.register({
    name: "look_at_window",
    description:
      "Tako 的手：看一个窗口，返回截图（1 像素 = 1 个窗口坐标点，除非截图比例说不是）、带坐标的文字、可以按的元素及其编号、应用和文件路径。默认是 Tako 粘着的窗口。和窗口内容有关的问题先看窗口，不要让主人复述。",
    parameters: { type: "object", properties: { window: WINDOW_ARG }, additionalProperties: false },
    sessionPermission: { readOnly: true },
    timeoutMs: 45000,
    execute: (raw) => run("look_at_window", ["window"], raw, 30000),
  });

  await sdk.tools.register({
    name: "fill_input",
    description:
      "Tako 的手：把写好的文字（或本机文件路径 files）填进窗口的输入框。只填不发：绝不按回车、不点发送按钮、不发送任何消息，主人自己核对后发。默认是 Tako 粘着的窗口。填完照实告诉主人，请他自己核对并发送。",
    parameters: {
      type: "object",
      properties: {
        text: { type: "string" },
        files: { type: "array", items: { type: "string" } },
        window: WINDOW_ARG,
      },
      additionalProperties: false,
    },
    timeoutMs: 60000,
    execute: (raw) => run("fill_input", ["text", "files", "window"], raw, 40000),
  });

  await sdk.tools.register({
    name: "operate_window",
    description:
      "Tako 的手：替主人操作一个窗口，一串动作依次执行，做完返回新截图和可按元素。动作：click/double_click/right_click（给 ref，或 text，或 x,y）、type（text）、key（keys，如 cmd+a、tab、esc）、scroll（x,y,amount，负数向下）、drag（x,y,x2,y2）、wait（seconds）、choose（ref 是下拉框，text 是选项文字）。先看再动，每次走一小段；在后台执行，需要主人拍板时会问主人。消息应用里回车被拒。",
    parameters: {
      type: "object",
      properties: {
        steps: { type: "array", items: { type: "object", properties: STEP_PROPERTIES, required: ["action"] } },
        window: WINDOW_ARG,
      },
      required: ["steps"],
      additionalProperties: false,
    },
    timeoutMs: 600000,
    execute: async (raw) => {
      const args = raw || {};
      const { sessionPath } = contextOf(args);
      const windowArg = typeof args.window === "string" && args.window.trim() ? args.window.trim() : undefined;
      const original = Array.isArray(args.steps) ? args.steps : [];
      let left = original.slice(0, 40);
      let prefix = "";
      for (let round = 0; round < 4; round += 1) {
        const sent = windowArg ? { steps: left, window: windowArg } : { steps: left };
        if (round > 0) sent.confirmed = true;
        const data = await callTako({
          fetchImpl,
          dataDir: sdk.dataDir,
          name: "operate_window",
          args: sent,
          sessionPath,
          timeoutMs: 150000,
        });
        if (!data.needs) {
          return pack("operate_window", windowArg ? { steps: original, window: windowArg } : { steps: original }, sessionPath, data, prefix);
        }
        const done = Array.isArray(data.done) && data.done.length ? "已经做了：" + data.done.join("；") : "";
        let answer = null;
        if (sessionPath) {
          try {
            answer = await sdk.userInteraction.ask({
              sessionPath,
              title: "Tako 要主人拍板",
              message: String(data.needs).slice(0, 400),
              timeoutMs: 180000,
            });
          } catch (err) {
            answer = null;
          }
        }
        const action = answer && answer.action ? String(answer.action) : "";
        if (action !== "confirmed") {
          const why =
            action === "rejected"
              ? "主人没批准"
              : action === "timeout"
                ? "主人一直没有回答（超时）"
                : action === "aborted"
                  ? "问话被取消了"
                  : "没有拿到主人的批准（这段对话没有可问的地方）";
          const text = [prefix, done, why + "：" + data.needs + "。已停下。"].filter(Boolean).join("\n");
          return { content: toContent(text), isError: true };
        }
        if (done) prefix += done + "\n";
        left = Array.isArray(data.remaining) ? data.remaining : [];
        if (!left.length) {
          return { content: toContent((prefix + "主人批准了，没有剩下的动作。").trim()) };
        }
      }
      return { content: toContent(prefix + "主人已经批准了四次，剩下的没有再问。"), isError: true };
    },
  });

  await sdk.tools.register({
    name: "run_in_app",
    description:
      "Tako 的手：在有脚本接口的应用里替主人运行 AppleScript（PowerPoint、Excel、Word、Keynote、Numbers、Pages、Mail、Safari、Chrome、备忘录、日历、提醒事项、Finder）。比点按钮快且准，能用就优先用。只能操作 app 指定的应用，不能运行 shell，不能发送。",
    parameters: {
      type: "object",
      properties: {
        script: { type: "string" },
        app: { type: "string", description: "应用名；不填就是 Tako 粘着的窗口的应用。" },
      },
      required: ["script"],
      additionalProperties: false,
    },
    timeoutMs: 120000,
    execute: (raw) => run("run_in_app", ["script", "app"], raw, 95000),
  });

  await sdk.tools.register({
    name: "point_at",
    description: "Tako 的手：在窗口上用墨圈标出包含这段文字的地方。主人问“哪里”“指给我看”时用。",
    parameters: {
      type: "object",
      properties: { text: { type: "string" }, window: WINDOW_ARG },
      required: ["text"],
      additionalProperties: false,
    },
    sessionPermission: { readOnly: true },
    timeoutMs: 45000,
    execute: (raw) => run("point_at", ["text", "window"], raw, 30000),
  });

  await sdk.tools.register({
    name: "look_at_file",
    description:
      "Tako 的手：把本机的 Word、PPT、表格、PDF 等文档转成每页的图片给你看，在后台做，不开应用。一次最多 6 页，first 是从第几页起。看文档版面和里面的图时用，不要为此打开应用。",
    parameters: {
      type: "object",
      properties: { path: { type: "string" }, first: { type: "integer" } },
      required: ["path"],
      additionalProperties: false,
    },
    sessionPermission: { readOnly: true },
    timeoutMs: 180000,
    execute: (raw) => run("look_at_file", ["path", "first"], raw, 150000),
  });
});
