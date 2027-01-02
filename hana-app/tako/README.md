# Tako 的手（Hana v2 App「tako」）

Tako 的身体不动，脑是 HanaAgent 会话。这个 App 把 Tako 的手（看窗口、填字、操作窗口、跑应用脚本、标文字、看文档页图、读聊天、打开微信对话、听课、到场提醒）做成模型可以调用的工具，任何 HanaAgent 会话都能用。

- 应用 id：`tako`；装在 `<HANA_HOME>/apps/tako/`
- 源码在仓库 `hana-app/tako/`，`sdk/` 是创建脚手架带的 App SDK 副本（安装后的 App 不能解析宿主 `node_modules`）

## 工具（本地名，宿主会给模型一个带应用前缀的调用名）

| 工具 | 原生命令 | 权限声明 |
| --- | --- | --- |
| `list_windows` | `windows` | 只读（免审） |
| `look_at_window` | `look` | 只读（免审） |
| `look_at_file` | 适配器内 `hana_files.page_pictures` | 只读（免审） |
| `point_at` | `point` | 只读（免审） |
| `fill_input` | `resolve` → `fill`；微信先 `titles` 对标题、必要时 `openChat`；网页框走 `script` 里的 `webfill` 页内填；Chrome 网页上传框走 `script` 里的 `webfill.UPLOAD`（分块交文件，`needs` 时用 `sdk.userInteraction.ask` 问主人，确认后带 `confirmed` 续传） | 默认审 |
| `operate_window` | `resolve` → `step`… → `endSteps` → `look`（浏览器点击后 `closeFileChooser`） | 默认审；`needs` 时用 `sdk.userInteraction.ask` 问主人 |
| `run_in_app` | `script`（只允许脚本白名单里的应用，脚本底线沿用 `guards.unsafe_script`） | 默认审 |
| `read_wechat` | 适配器里 `wechat_reader`（未配置时如实说读不到） | 只读（免审） |
| `chat_messages` | `resolve` → `chatMessages`（只读钉钉窗口可见的消息） | 只读（免审） |
| `open_chat` | `resolve` → `openChat`（微信按名字打开对话，要前台） | 默认审 |
| `listen` | `listenStart` / `listenStop`；声音片经 `/listen/piece` 交本机 `listen_worker.py` 转写 | 默认审 |
| `remind_at_arrival` | 适配器里 `hana_arrivals`（到场时用 `notify` 或对话提醒） | 默认审 |

结果的图片以 `{type:"image", mimeType, data}` 内容块随文字一起返回（`look_at_window` 的截图、`operate_window` 做完后的截图、`look_at_file` 的页图）。

网页上传（`fill_input` 带 `files` 到 Chrome 窗口）：只走 Chrome；一次总大小上限 300 MB，超了直接说太大；每个网站同一段会话第一次传前问主人一次（内存记住，重启要重问）；只把文件交给页面的上传框，不弹系统的选择框、不点提交或发布；接完后看页面三轮回执，看不出开始就照实说。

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

- 群里/钉钉按名字打开对话：`open_chat` 只做微信。
- 系统提醒事项接进了内存比对（提醒事项里提到某个聊天名，打开那段聊天时提醒一次）；日历只收进内存，没有拿它做提醒。
- 听课的自动要点生成没搬：`listen` 的 note 由模型写；全文和笔记在 stop 时存文件。
