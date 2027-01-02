<p align="center">
  <img src="docs/assets/icon.png" width="60" alt="Tako 图标：一团黑色的小章鱼">
</p>

<h1 align="center">Tako · HanaAgent 的感知和手脚</h1>
<p align="center">你在哪个窗口做事，它就在哪个窗口边上，替 HanaAgent 看、听、动手。<br>双击小章鱼，说「帮我回一下」。</p>

这是 JoeSangAI/Tako 的 fork（自 Tako 0.3.26）。在这个版本里，Tako 的原生身体留着，
原来的 Python 大脑停用了，换成 HanaAgent 的会话与记忆：Tako 是 HanaAgent 的感知和手脚，
用 Tako 就是在用 HanaAgent。

## 组成

- **Tako.app（Mac）**：原生小章鱼。贴窗跟随、看窗（截图 + 带坐标文字 + 可按元素）、后台点按和填字、
  面板窗口、右 ⌥ 说话、⌃ 圈点。里面还带一个 Python 适配器，管原生命令队列、会话投递和状态。
- **Hana v2 App「tako」**（装在 HanaAgent 里）：把 Tako 的本事做成 HanaAgent 会话能调用的工具：
  列窗口、看窗、填字、操作窗口、看文件、读聊天、听课、到场提醒等。危险动作走 HanaAgent 的审核。
- **HanaAgent** 自身不用改：会话记录、长期记忆、`automation` 与 `notify` 都用它现成的。

原来那份 Python 大脑（Codex 线程、托付、梯子等）停用了，原文件在
`Sources/brain/tako_server_upstream.py`，只作参照。

## 先看哪份

- [docs/HANA.md](docs/HANA.md)：现在这套的架构、数据位置和开发方式。
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)：原版 Tako 的架构，保留作参照。
- 原版 Tako（上游）：[发布与下载](https://github.com/JoeSangAI/Tako/releases/latest/download/Tako.zip) · [仓库](https://github.com/JoeSangAI/Tako)

## 开发

```bash
TAKO_SIGN_IDENTITY="Tako Local" ./run.sh     # 编译、签名、重装并重启
.build/python/bin/python3 tests/test_hana_server.py
.build/python/bin/python3 tests/test_hana_tools.py
.build/python/bin/python3 tests/test_hanako_link.py
node tests/test_tako_client.mjs
```

Hana v2 App 的源码在 `hana-app/tako/`，装到 `~/.hanako-cn/apps/tako`。

## 许可

MIT，见 [LICENSE](LICENSE)。原版 Tako © Joe Sang。
