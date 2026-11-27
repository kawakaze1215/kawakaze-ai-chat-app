const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('__host', {
  dragStart: () => ipcRenderer.send('dragStart'),
  dragEnd: () => ipcRenderer.send('dragEnd'),
  wheelScale: (dir) => ipcRenderer.send('wheelScale', dir),  // 滚轮缩放（2026-11-13）
  chatSend: (text) => ipcRenderer.send('chatSend', String(text || '')),  // 聊天输入（2026-11-15）
  setIgnoreMouse: (ignore) => ipcRenderer.send('setIgnoreMouse', !!ignore),  // 透明像素穿透（2026-11-26）
  onCursor: (fn) => ipcRenderer.on('cursor', (_e, data) => fn(data)),        // 全局光标余光+命中（2026-11-26）
});