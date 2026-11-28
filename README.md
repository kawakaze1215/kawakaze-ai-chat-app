# Kawakaze · Desktop Companion (UI shell)

![Kawakaze](screenshot-main.png)

A local-first AI companion for Windows: a chat window with a built-in Live2D stage and dynamic weather/time sky, plus an independent 2.5-head chibi floating desktop pet. Chat history, memories, and API keys stay on your own machine — nothing is uploaded except the model requests you configure.

> **This repository contains the Electron UI shell only.**
> The Python "brain" (`core_daemon.exe` — chat, emotion, memory, retrieval, distillation, daily diary, local weather, auto-backup) is closed source and ships as a ready-to-run portable build in
> [Releases](https://github.com/kawakaze1215/kawakze-ai-chat-app/releases).

## How it works

The Electron main process (`pet/unified.js`) spawns the local daemon as a child process, talks to it over loopback HTTP + SSE, and renders both the main chat window (with the embedded Live2D stage + Canvas sky) and the transparent chibi desktop pet window in real time.

```
┌──────────────────┐   HTTP + SSE (127.0.0.1)   ┌───────────────────┐
│  Electron shell  │ ◄────────────────────────► │  core_daemon.exe  │
│  chat + chibi    │                            │  (closed source)  │
└──────────────────┘                            └───────────────────┘
```

Single-instance lock, tray icon with unread badge, closing the window keeps the app alive in the tray, and quitting runs exit distillation before tearing down the daemon.

## Contents

| Path | Description |
|---|---|
| `pet/unified.js` | Main process: single instance, tray, global hotkey, windows, daemon supervision |
| `pet/chat.html`, `pet/chat.js` | Main chat window UI, memory/diary drawer, and real-time weather/time sky canvas |
| `pet/index.html`, `pet/app.js` | Built-in Live2D stage (PixiJS + Cubism 4, lip-sync, spring physics) |
| `pet/chibi.html`, `pet/chibi.js` | Transparent 2.5-head chibi desktop pet (click-through, drag swing, head-pat, mini input) |
| `pet/preload.js`, `pet/preload_chat.js` | Context-isolated IPC bridges |
| `pet/assets/` | PixiJS, Cubism 4 runtime, Cubism Core |
| `live2d.psd` | Author's own hand-drawn fan-art PSD for testing/reference |

## Not included

- The Python brain and its persona / memory pipeline (closed source; see [Releases](https://github.com/kawakaze1215/kawakze-ai-chat-app/releases)).
- Official game assets. *Kawakaze* belongs to Azur Lane (© Manjuu / Yostar). To run the Live2D stage from source, place your Cubism 4 model at `pet/model/` (`kawakaze.moc3`, `kawakaze.model3.json`, `kawakaze.physics3.json`, `tex/texture_00.png`).
- Any real configuration, personal memory database, or API keys.

## Running it locally

Requirements: Node 18+, Windows.

1. Download the latest release build from [Releases](https://github.com/kawakaze1215/kawakze-ai-chat-app/releases) and copy `core_daemon.exe` (and `data/soul.enc`, `config.toml`) to the repo root next to `pet/`.
2. `cd pet && npm install`
3. `npm start`

Configure your DeepSeek / Volcengine Ark API keys inside the app (`API 设置`), not in this repo. Keys are stored locally and encrypted with Windows DPAPI under `data/`, never in plain text here.

## 中文简介

江风是运行在本机的桌面陪伴程序：Electron 负责聊天主窗（内置正比 Live2D 舞台与实时天气/时间动态天空）、独立 2.5 头身 Q 版悬浮桌宠、托盘与进程托管，Python 核心大脑以本地 HTTP + SSE 提供对话、情绪、向量混合记忆、每日日记、本地天气感知与自动备份。本仓库仅公开 Electron 外壳源码；开箱即用的便携整合版请直接前往 [Releases](https://github.com/kawakaze1215/kawakze-ai-chat-app/releases) 下载。

## Credits

- [PixiJS](https://pixijs.com/) — MIT
- [pixi-live2d-display](https://github.com/guansss/pixi-live2d-display) — MIT
- Live2D Cubism SDK / Cubism Core — © Live2D Inc., proprietary, see `NOTICE.md`
- *Kawakaze* character — © Manjuu / Yostar, *Azur Lane*

## License

Published for reading and reference only. No license is granted for redistribution or commercial use — all rights reserved by the author.
Third-party components remain under their own licenses (see `NOTICE.md`).
