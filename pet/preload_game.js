const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('kawakazeGame', {
  getStatus: () => ipcRenderer.invoke('games:status'),
  start: (payload) => ipcRenderer.invoke('games:start', payload || {}),
  stop: (payload) => ipcRenderer.invoke('games:stop', payload || {}),
  setConfig: (payload) => ipcRenderer.invoke('games:config', payload || {}),
  sendChat: (payload) => ipcRenderer.invoke('games:chat', payload || {}),
  onEvent: (fn) => {
    const handler = (_e, ev) => fn(ev);
    ipcRenderer.on('daemon:event', handler);
    return () => ipcRenderer.removeListener('daemon:event', handler);
  },
  setMini: (isMini) => ipcRenderer.invoke('game:setMini', !!isMini),
  setPin: (pinned) => ipcRenderer.invoke('game:setPin', !!pinned),
  setOpacity: (val) => ipcRenderer.send('game:setOpacity', Number(val)),
  minimize: () => ipcRenderer.send('game:minimize'),
  close: () => ipcRenderer.send('game:close'),
});
