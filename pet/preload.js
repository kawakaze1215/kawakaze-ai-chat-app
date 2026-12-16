const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('__host', {
  dragStart: () => ipcRenderer.send('dragStart'),
  dragEnd: () => ipcRenderer.send('dragEnd'),
  wheelScale: (dir) => ipcRenderer.send('wheelScale', dir),  // 滚轮缩放（2026-11-13）
  chatSend: (text) => ipcRenderer.send('chatSend', String(text || '')),  // 聊天输入（2026-11-15）
  spaceStep: () => ipcRenderer.send('spaceStep'),  // 调试/触发一次空间自主活动（2026-11-30）
  spaceTouch: (action) => ipcRenderer.invoke('space:touch', {
    source: 'chibi',
    action: action === 'poke' ? 'poke' : 'pat',
  }),
  setIgnoreMouse: (ignore) => ipcRenderer.send('setIgnoreMouse', !!ignore),  // 透明像素穿透（2026-11-26）
  onCursor: (fn) => {  // 全局光标余光+命中（2026-11-26），返回退订函数
    const handler = (_e, data) => fn(data);
    ipcRenderer.on('cursor', handler);
    return () => ipcRenderer.removeListener('cursor', handler);
  },
  onHostCmd: (fn) => {  // 结构化宿主指令分发（Wave 5 #13），返回退订函数
    const handler = (_e, msg) => fn(msg);
    ipcRenderer.on('pet:cmd', handler);
    return () => ipcRenderer.removeListener('pet:cmd', handler);
  },
});