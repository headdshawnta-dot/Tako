# Tako 的手（Hana v2 App「tako」）

Tako 的身体不动，脑是 HanaAgent 会话。这个 App 把 Tako 的手（看窗口、填字、操作窗口、跑应用脚本、标文字、看文档页图）做成模型可以调用的工具，任何 HanaAgent 会话都能用。

- 应用 id：`tako`；装在 `<HANA_HOME>/apps/tako/`
- 源码在仓库 `hana-app/tako/`，`sdk/` 是创建脚手架带的 App SDK 副本（安装后的 App 不能解析宿主 `node_modules`）

## 工具（本地名，宿主会给模型一个带应用前缀的调用名）

| 工具 | 原生命令 | 权限声明 |
| --- | --- | --- |
| `list_windows` | `windows` | 只读（免审） |
| `look_at_window` | `look` | 只读（免审） |
| `look_at_file` | 适配器内 `hana_files.page_pictures` | 只读（免审） |
| `point_at` | `point` | 只读（免审） |
| `fill_input` | `resolve` → `fill` | 默认审 |
| `operate_window` | `resolve` → `step`… → `endSteps` → `look` | 默认审；`needs` 时用 `sdk.userInteraction.ask` 问主人 |
| `run_in_app` | `script`（只允许脚本白名单里的应用，脚本底线沿用 `guards.unsafe_script`） | 默认审 |

结果的图片以 `{type:"image", mimeType, data}` 内容块随文字一起返回（`look_at_window` 的截图、`operate_window` 做完后的截图、`look_at_file` 的页图）。

## 怎么够到 Tako

1. Tako 的适配器（`Sources/brain/hana_server.py`）每次启动把 `{port, token}` 写进
   `~/Library/Application Support/Tako/hana-bridge/api.json`，同时镜像到
   `<HANA_HOME>/app-data/tako/api.json`（0600）。
2. App 从 `sdk.dataDir/api.json` 读端口和令牌（读不到再试 hana-bridge 那份）。
3. App 用 `sdk.network.fetch` POST `http://127.0.0.1:<port>/tool`，body `{name, args, sessionPath}`，头 `X-Tako-Token`；
   清单里声明了 `network: {allowedHosts: ["127.0.0.1"], allowLocalhost: true, methods: ["POST"]}`。
4. 适配器 `/tool` 交给 `Sources/brain/hana_tools.py`，那里用 `_native_call` 下原生命令并整理成文字 + 图。
5. `sessionPath` 让适配器知道调用来自哪段会话：这段会话若属于某个窗口（`sessions.json` 里的 `window:<bundle>:<id>`），
   工具不传 `window` 时默认用那个窗口；否则用 Tako 现在粘着的窗口。

## 装与开

1. 用 `extension_manager` 从本目录安装（`source: {type: "local", path: ".../hana-app/tako"}`），由主人在安装确认卡上批准；
   清单声明了 `app/tools.expose-to-model`，批准时一并授予「给模型用」。
2. 若安装时没有授予，到 设置 › 安全 › 应用能力 里给 Tako 打开「给模型用」。
3. 在会话里说「看看我窗口上有什么」应当调用 `list_windows` / `look_at_window`。

## 本批没搬过来的（别当作有）

- 微信指定对话的填写（`chat` 参数、对话确认、排队等待主人到窗口）。微信窗口的 `fill_input` 直接回「还没接上」。
- Chrome 网页框的后台填法（`field`、webfill、上传文件）。
- `read_wechat`、钉钉 `chatMessages` 作为工具；`openChat` 只用于填字前打开对话。
- `listen`（`listenStart` / `listenStop` 及其笔记）。
- 排队（`needsFront` 时先排着、主人到窗口自动放）和标完不在前台时的补标；现在都如实回执「还没做」。
- 前台借用（`borrowFront`）、文件选择框关闭（`closeFileChooser`）。
