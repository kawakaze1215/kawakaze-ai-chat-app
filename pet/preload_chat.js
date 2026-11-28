const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('kawakaze', {
  getInit: () => ipcRenderer.invoke('chat:init'),
  send: (payload) => ipcRenderer.invoke('chat:send', payload),
  getMemory: () => ipcRenderer.invoke('chat:memory'),
  writeDiary: () => ipcRenderer.invoke('kawakaze:writeDiary'),
  refreshWeather: () => ipcRenderer.invoke('weather:refresh'),
  setApiKey: (payload) => ipcRenderer.invoke('chat:setKey', payload),
  togglePet: () => ipcRenderer.invoke('pet:toggle'),
  setStageMode: (on) => ipcRenderer.send('win:stageMode', !!on),
  copyMobileUrl: () => ipcRenderer.invoke('app:copyMobile'),
  minimize: () => ipcRenderer.send('win:minimize'),
  hideToTray: () => ipcRenderer.send('win:hide'),
  requestClose: () => ipcRenderer.send('win:requestClose'),
  quitApp: () => ipcRenderer.send('app:quit'),
  onEvent: (fn) => ipcRenderer.on('daemon:event', (_e, ev) => fn(ev)),
  onPetStatus: (fn) => ipcRenderer.on('pet:status', (_e, on) => fn(on)),
  onAskClose: (fn) => ipcRenderer.on('win:askClose', () => fn()),
});
