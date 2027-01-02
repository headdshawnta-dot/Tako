# Tako × HanaAgent（现在这套）

这个仓库是 JoeSangAI/Tako 的 fork。现在运行的不是原版 Python 大脑，而是 HanaAgent：
Tako 的原生 app 是 HanaAgent 的感知和手脚（贴窗、读窗、后台点按与填字、说话键、圈点），
会话、记忆、定时与通知都在 HanaAgent 里。原版大脑的入口已换成薄入口，原文件另存
`tako_server_upstream.py` 只作参照，不运行。

## 三块

| 块 | 在哪 | 干什么 |
|---|---|---|
| 原生身体 | `Sources/native/`（Swift），`Tako.app` | 章鱼、贴窗跟随、看窗（截图 + 带坐标文字 + 可按元素）、后台点按/填字/填网页/滚动、面板窗口、右 ⌥ 说话、⌃ 圈点、拖文件；系统权限归它 |
| 适配器 | `Sources/brain/hana_*.py`、`hanako_link.py` | 神经：收原生状态（`/stuck` `/watching` `/current` `/ask`）、把话送进 HanaAgent 会话、把回复和状态给面板、调原生命令、地点键→会话的映射、聊天确认、页图、工具后端 |
| 手 App | `hana-app/tako/` → `~/.hanako-cn/apps/tako` | Hana v2 App「tako」：把 Tako 的本事做成 model-loop 工具给 HanaAgent 会话调用；危险动作走 HanaAgent 的审核 |

HanaAgent 自身不改：会话记录、长期记忆、`automation`、`notify` 都用它现成的。

## 文件一览（Sources/brain）

- `tako_server.py`：原生 app 启动的入口，只 `import hana_server`（名字保留）。
- `tako_server_upstream.py`：原版 Python 大脑，不运行。
- `hana_server.py`：适配器本体。路由：`GET /`（面板，带 `?t=`）、`/state?after=<gen>`、`/history?key=`、
  `/native/next`（20 秒长轮询）、`POST /native/result` `/native/current` `/stuck` `/watching` `/desktop` `/ask`
  `/panel-say` `/stop` `/tool` `/ladder/sources`；所有路由校验 `hana-bridge/token`（`?t=` 或 `X-Tako-Token`）。
  还负责 `_native_call`（往 `requests/` 放请求、等 `results/`）、`_place()`（当前地点）、`_say`（一轮）、
  `_collect_context`（窗口上下文）、`_snapshot`。启动时清一次桥目录里上次留下的旧文件（`requests/` `inflight/`
  `results/`，只清启动前就有的）；`/native/result` 收到结果后先删对应的 `inflight/` 文件再写结果。
- `hanako_link.py`：调 HanaAgent 本地服务（`~/.hanako-cn/server-info.json` 的 port/token）。HTTP：
  列会话、`POST /api/sessions/new` 建会话、读消息；WebSocket `/ws?token=`：发 `prompt`、认
  `session_user_message` 的 `clientMessageId`→`streamId`、收 `text_delta` 到 `stream_turn_end`，
  同一连接上 `interject`（流式中追加）与 `abort`（停止）。
- `hana_chat.py`：`/current` 的聊天权威（微信顶部条、钉钉聊天名、looking / 确认 / 认不出、seq 防乱序）；
  聊天应用→会话（`wechat` / `dingtalk`，聊天名只作上下文，每个聊天各记各的已读游标）；只在主人开口那一轮读消息（微信走 wechat_reader，要本机配了 wxexport；钉钉读屏上
  可见的几条，内容指纹当游标，只在内存）。
- `hana_files.py`：doc / ppt / pdf 转前几页图（Quick Look 或 pdftoppm，LibreOffice 转 PDF）；>400KB 的图
  压成 1600px JPEG。
- `hana_tools.py`：工具的后端处理，经 `_native_call` 走 `Sources/native/Hands.swift` 的 `run()`。
- `hana_fills.py`：`fill_input` 的微信指定对话（`chat`，先核对标题）、网页框（`field`，webfill）与 Chrome 网页
  上传框（`files`，`webfill.UPLOAD`，分块 base64，一次最多 300 MB）；要前台的排队（`needsFront`，30 分钟过期，
  可 `cancel`）；不确定的粘贴当终态。上传前按会话记网站同意（`UploadConsent`，只在内存），第一次问主人。
- `hana_arrivals.py`：到场提醒（`remind_at_arrival`）；`/ladder/sources` 只收进内存比对聊天名。
- `hana_listen.py`：听课（要本机 Whisper）。
- 原版大脑的其余模块（turns/hands/entrusted/ladder/records/ontology/office/codex_runtime 等）还在，
  作为参照，不在这条链上。

## 数据在哪（本机）

```
~/Library/Application Support/Tako/
  panel.log  server.err
  hana-bridge/
    token            本次启动的令牌（0600，每次启动重写）
    api.json         {port, token}，给 Hana v2 App 读；同时镜像到 ~/.hanako-cn/app-data/tako/api.json
    sessions.json    地点键 → HanaAgent 会话 {sessionId, sessionPath, created, lastUsed}
    state.json       stuck（贴住的窗口）/ watching / tempKey
    requests/ inflight/ results/    适配器 ↔ 原生的命令
    panel/           面板里说过的话
```

HanaAgent 的会话记录在 `~/.hanako-cn/studios/<studio>/agents/hanako/sessions/*.jsonl`
（`/history` 从这里读）。Tako 不另写每日记录。

## 一段对话怎么走

- 地点键：贴住窗口 `window:<bundle>:<id>`；认不出或没 id 的窗口 `window:temp:<bundle>:<hex>`；
  桌面 `desktop`；聊天应用一条会话 `wechat`、`dingtalk`（和谁聊、哪天聊都一样，没确认或认不出哪段
  聊天也归它）。哪段聊天（名字、最近消息）只在当轮的话里，不进键。
- 每个键对应一条 HanaAgent 会话（`sessions.json`）；第一次用到这个地点就 `POST /api/sessions/new`
  建一条（Hanako 的 agentId）。映射的 sessionId 不在 `GET /api/sessions` 的活跃列表里了（主人手动归档或
  删掉）→ 下次用到时新建一条并换掉映射；不按时间过期，也不自动归档。启动时把按聊天的旧键（`wechat:<…>`、
  `title:…`、`window:<微信/钉钉>:<…>`、`dingtalk:<名字>`）合并成 `wechat` / `dingtalk`，取 lastUsed 最新的
  一条接着用，其余旧键删掉（幂等）。
- 主人说话（面板 `/panel-say`，或右 ⌥ 说话/气泡 `/ask`）→ `_say(key, text, files, points)` → 拼一段
  「（Tako 传话…）」＋窗口文字/元素/截图附件＋圈点＋文件＋主人说 → `hanako_link.run_turn`（WS `prompt`）
  → 流式回复写进 `/state`，面板从 `/state?after=` 拿；历史用 `/history`。
- 同一地点正在回话时又说话 → `interject` 并进这一轮（聊天应用里换了聊天的话，这句带上现在这段聊天和它最近的消息）；`/stop` → `abort`。
- 面板页：`GET /?t=<token>`；抬头显示贴住的窗口 / 「正在看…」/ 聊天名 / 没认出哪段聊天。

## 工具（Hana v2 App「tako」）

12 个：`list_windows`、`look_at_window`、`fill_input`、`operate_window`、`run_in_app`、`point_at`、
`look_at_file`、`read_wechat`、`chat_messages`、`open_chat`、`listen`、`remind_at_arrival`。

- App（Node）→ `POST /tool`（带 token）→ `hana_tools.py` → `_native_call` → 原生 `run()` → 结果
  整理成 `{ok, text, images}`。
- 权限：只读的 `list_windows`、`look_at_window`、`look_at_file`、`point_at` 免审；其余走 HanaAgent
  的审核；`operate_window` 遇要拍板的动作、`fill_input` 遇首次往某网站上文件，会 `sdk.userInteraction.ask`
  确认后带 `confirmed` 续跑。
- 网页上传（`fill_input` 带 `files` 到 Chrome 窗口）：页内 `webfill.UPLOAD` 先 `find`（按 `field` 的名字、
  文件类型 kind、accept 打分），只在 error=button 时 `catch`（页内点一下上传按钮并 preventDefault 截住系统选择框）；
  文件按 1.5 MB 一块 base64 `chunk`，`set` 用 DataTransfer 交给框并触发 input/change；不点提交或发布，
  失败 `drop` 清理；`set` 后按 1.5/2.5/4 秒三轮 `check` 看文件名/进度/完成/失败，看不出开始就照实说。
  只 Chrome；一次总大小上限 300 MB（超过直接说太大）。拍板按会话+网站记在内存，进程重启重问；
  拒绝/超时/中止就不传并 `drop`。
- 硬边界在原生：只填不发、消息应用拒 Enter、密码框拒、不代主人切窗口。

## 到点与到场

- 到点：Tako 会话被告诉「到点用 HanaAgent 的 `automation`（at/every/cron，后台 Agent 会话跑）、
  通知用 `notify`」，不造 Tako 自己的定时器。
- 到场：`remind_at_arrival` 记一条等人/等聊天的事项；`/current` 确认到那段聊天、或 `/stuck`
  `/native/arrival` 表示到达时，往该地点的会话发一条提示。提醒事项只在内存里比对聊天名，日历只收不触发。

## 开发与测试

- 构建并重装：`TAKO_SIGN_IDENTITY="Tako Local" ./run.sh`（先 pkill Tako，再编译签名打开；
  约 1.5 分钟）。只出包用 `scripts/build_app.sh .build/Tako.pending`。
- 现役测试：`tests/test_hana_server.py`、`tests/test_hana_tools.py`、`tests/test_hanako_link.py`、
  `tests/test_tako_client.mjs`（Node）。
- 跑原版的 `tests/test_guards.py` 请用自带的 Python 3.12（`.build/python/bin/python3`），系统
  python3 是 3.9 会因 asyncio 报错。这套里还有少数围着已停用大脑写的断言（旧 `tako_server`、
  章鱼缩到窗口下面）会失败，属原版行为，见该文件的注释；`tests/test_turns.py` 等旧大脑测试停用。
- `scripts/check_public.sh` 要 `.local/deny.txt`（私密词表，不进仓库）；缺它检查不跑。
- Hana v2 App 的源码在 `hana-app/tako/`，用 hana-app-creator 的 validate/smoke 校验，装到
  `~/.hanako-cn/apps/tako`，在 HanaAgent 的设置里给它的工具开「给模型用」。
- 原版的文档（`docs/ARCHITECTURE.md`、`docs/CONFIG.md` 等）和 `README` 历史讲的是原来的大脑，只作参照。
