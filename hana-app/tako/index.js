// Tako's hands for any HanaAgent session.
// Twelve tools, all ending in Tako's adapter (POST /tool on 127.0.0.1) and then in Tako's native hands.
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
      "Tako 的手：把文字填进窗口的输入框，不发送。files 是一起放进去的本机文件绝对路径。填到微信时用 chat 指定对话名，会先打开那段对话；粘在微信上且不填 chat 就是当前对话。Chrome 网页里用 field 说填哪个框，在后台填，框里原有的字会被替换，空 text 就是清空；Chrome 网页的上传框用 files 交文件（可加 field 说哪个上传框），在后台交，不弹系统的文件选择框，也不点提交或发布；文件会离开这台电脑，同一段对话第一次传到某个网站前会先问主人一次。要前台才能放时会排好，主人切过去自动放；再调一次替换排着的，cancel:true 取消（带 chat 只取消给那个人的）。绝不按回车、不点发送按钮。填完照实告诉主人，请他自己核对并发送。",
    parameters: {
      type: "object",
      properties: {
        text: { type: "string" },
        files: { type: "array", items: { type: "string" } },
        window: WINDOW_ARG,
        chat: { type: "string", description: "微信里要填给的对话名（先打开那段、确认是它再填）；不填就是现在开着的那段。" },
        field: { type: "string", description: "网页里填哪个框：框的标签、占位文字或旁边的标题，如 Lyrics、Song Title；传文件就是说哪个上传框（上传按钮或那一块上的字）。不填就是光标所在的框。" },
        cancel: { type: "boolean", description: "取消排着的那份；带 chat 只取消给那个人的。" },
      },
      additionalProperties: false,
    },
    timeoutMs: 600000,
    execute: async (raw) => {
      const args = raw || {};
      const { sessionPath } = contextOf(args);
      // `confirmed` is never taken from the model's own args: only this code adds it, and only after the owner agreed.
      const sent = cleanArgs(["text", "files", "window", "chat", "field", "cancel"], args);
      const data = await callTako({
        fetchImpl,
        dataDir: sdk.dataDir,
        name: "fill_input",
        args: sent,
        sessionPath,
        timeoutMs: 580000,
      });
      if (!data.needs) return pack("fill_input", sent, sessionPath, data);
      // A file hand-over leaves this Mac: the backend asks first, the question goes to the owner once per site.
      const needs = String(data.needs).slice(0, 400);
      let answer = null;
      if (sessionPath) {
        try {
          answer = await sdk.userInteraction.ask({
            sessionPath,
            title: "Tako 要主人拍板",
            message: needs,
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
        return { content: toContent(why + "：" + needs + "没有上传，什么都没传。"), isError: true };
      }
      const data2 = await callTako({
        fetchImpl,
        dataDir: sdk.dataDir,
        name: "fill_input",
        // The site the owner saw is echoed back: the backend will not take that yes for another site.
        args: { ...sent, confirmed: true, confirmedSite: String((data.ask && data.ask.site) || "") },
        sessionPath,
        timeoutMs: 400000,
      });
      return pack("fill_input", sent, sessionPath, data2);
    },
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

  await sdk.tools.register({
    name: "read_wechat",
    description: "Tako 的手：读主人某段微信对话最近的消息（chat 是对话名，limit 默认 30，最多 200）。要某段微信的来龙去脉或别人发来的文件时先读它，不要去滚微信窗口。文件消息后面写着本机路径，直接读那个文件。",
    parameters: {
      type: "object",
      properties: { chat: { type: "string" }, limit: { type: "integer" } },
      required: ["chat"],
      additionalProperties: false,
    },
    sessionPermission: { readOnly: true },
    timeoutMs: 45000,
    execute: (raw) => run("read_wechat", ["chat", "limit"], raw, 30000),
  });

  await sdk.tools.register({
    name: "chat_messages",
    description: "Tako 的手：读钉钉窗口里现在开着的那段聊天能看到的步骤消息（谁说的、时间、文字）。只从钉钉窗口读，不截图。chat 给对话名时会先核对现在开着的是不是它。",
    parameters: {
      type: "object",
      properties: { chat: { type: "string" }, window: WINDOW_ARG },
      additionalProperties: false,
    },
    sessionPermission: { readOnly: true },
    timeoutMs: 30000,
    execute: (raw) => run("chat_messages", ["chat", "window"], raw, 15000),
  });

  await sdk.tools.register({
    name: "open_chat",
    description: "Tako 的手：在微信里按名字打开一段对话（用真鼠标点，微信在前台且主人手停下时才做）。主人要看某段对话时用；换对话后说清打开了哪段。",
    parameters: {
      type: "object",
      properties: { name: { type: "string" }, window: WINDOW_ARG },
      required: ["name"],
      additionalProperties: false,
    },
    timeoutMs: 45000,
    execute: (raw) => run("open_chat", ["name", "window"], raw, 30000),
  });

  await sdk.tools.register({
    name: "listen",
    description: "Tako 的手：陪主人听课。start 开始听（只听窗口所在应用的声音，本机转文字）；note 把 text 记进笔记；read 读到目前为止的全文和笔记；stop 结束，把笔记和全文存成文件并返回路径。",
    parameters: {
      type: "object",
      properties: {
        action: { type: "string", enum: ["start", "note", "read", "stop"] },
        text: { type: "string" },
        window: WINDOW_ARG,
      },
      required: ["action"],
      additionalProperties: false,
    },
    timeoutMs: 180000,
    execute: (raw) => run("listen", ["action", "text", "window"], raw, 170000),
  });

  await sdk.tools.register({
    name: "remind_at_arrival",
    description: "Tako 的等人提醒：主人说到某个聊天（chat）或某个应用的窗口（app/title）时要做的事记下来，等主人真到了那里就提醒他（只提醒一次）。action 默认 add，也给 list（看排着的）和 cancel（id 用 list 里的值）。",
    parameters: {
      type: "object",
      properties: {
        action: { type: "string", enum: ["add", "list", "cancel"] },
        chat: { type: "string", description: "微信或钉钉里的一段对话名。" },
        app: { type: "string", description: "应用名，如 微信、钉钉、Safari、Finder。" },
        title: { type: "string", description: "窗口标题里的一段字。" },
        text: { type: "string", description: "到了那里要跟主人说的话。" },
        id: { type: "string", description: "cancel 时要取消的那条 id。" },
      },
      additionalProperties: false,
    },
    timeoutMs: 20000,
    execute: (raw) => run("remind_at_arrival", ["action", "chat", "app", "title", "text", "id"], raw, 10000),
  });
});
