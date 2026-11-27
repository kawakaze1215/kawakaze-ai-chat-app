# Kawakaze · Desktop Companion (UI shell)

![Kawakaze](screenshot-main.png)

A local-first AI companion for Windows: a transparent Live2D pet living on your
desktop, plus a chat window. Chat history, memories and API keys stay on your
own machine — nothing is uploaded except the model requests you configure.

> **This repository contains the Electron UI shell only.**
> The Python "brain" (`core_daemon.exe` — chat, emotion, memory, retrieval,
> distillation) is closed source and ships as a ready-to-run build in
> [Releases](https://github.com/kawakaze1215/kawakaze-ai-chat-app/releases).

## How it works

The Electron main process spawns the local daemon as a child process, talks to
it over loopback HTTP + SSE, and renders two windows: a frameless transparent
Live2D pet and a chat window. Both windows stay in sync through the daemon.

```
┌──────────────────┐   HTTP + SSE (127.0.0.1)   ┌───────────────────┐
│  Electron shell  │ ◄────────────────────────► │  core_daemon.exe  │
│  pet + chat      │                            │  (closed source)  │
└──────────────────┘                            └───────────────────┘
```

Single-instance lock, tray icon with unread badge, closing a window keeps the
app alive in the tray, and quitting tears down the daemon.

## Contents

| Path | Description |
|---|---|
| `pet/unified.js` | Main process: single instance, tray, windows, daemon supervision |
| `pet/index.html`, `pet/app.js` | Transparent Live2D pet window (PixiJS + Cubism 4) |
| `pet/chat.html`, `pet/chat.js` | Chat window UI |
| `pet/preload.js`, `pet/preload_chat.js` | Context-isolated bridges |
| `pet/assets/` | PixiJS, Cubism 4 runtime, Cubism Core |

## Not included

- The Python brain and its persona / memory pipeline (closed source).
- The Live2D character model. *Kawakaze* belongs to Azur Lane (© Manjuu /
  Yostar); the model is **not** redistributed here. To run the pet window,
  place your own Cubism 4 model at `pet/model/` using the same file names the
  original project expects (`kawakaze.moc3`, `kawakaze.model3.json`,
  `kawakaze.physics3.json`, `tex/texture_00.png`).
- Any real configuration or API keys.

## Running it locally

Requirements: Node 18+, Windows.

1. Download a release build and copy `core_daemon.exe` to the repo root
   (so it sits next to `pet/`, `unified.js` looks for it there).
2. `cd pet && npm install`
3. `npm start`

Optional: `npm start` with a shortcut, or run `start-pet.vbs` for a
console-free launch.

Configure the model provider inside the app (`API 设置`), not in this repo.
Keys are stored encrypted with Windows DPAPI under `data/` in the release
build, never in plain text here.

## 中文简介

江风是运行在本机的桌面陪伴程序：Electron 负责透明 Live2D 桌宠、聊天窗、托盘与进程托管，Python 核心大脑以本地 HTTP + SSE 提供对话、情绪与长期记忆。本仓库只包含 Electron 外壳源码，核心大脑与角色模型均不在此提供；可运行版本见 Releases。

## Credits

- [PixiJS](https://pixijs.com/) — MIT
- [pixi-live2d-display](https://github.com/guansss/pixi-live2d-display) — MIT
- Live2D Cubism SDK / Cubism Core — © Live2D Inc., proprietary, see `NOTICE.md`
- *Kawakaze* character — © Manjuu / Yostar, *Azur Lane*

## License

Published for reading and reference only. No license is granted for
redistribution or commercial use — all rights reserved by the author.
Third-party components remain under their own licenses (see `NOTICE.md`).
