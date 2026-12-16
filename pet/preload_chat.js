const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('kawakaze', {
  getInit: () => ipcRenderer.invoke('chat:init'),
  send: (payload) => ipcRenderer.invoke('chat:send', payload),
  getMemory: (opts) => ipcRenderer.invoke('chat:memory', opts || {}),
  updateMemory: (payload) => ipcRenderer.invoke('memory:update', payload),
  deleteMemory: (payload) => ipcRenderer.invoke('memory:delete', payload),
  restoreMemory: (payload) => ipcRenderer.invoke('memory:restore', payload),
  pinMemory: (id, pinned) => ipcRenderer.invoke('memory:pin', { id, pinned: !!pinned }),
  getMemoryRevisions: (payload) => ipcRenderer.invoke('memory:revisions', payload || {}),
  getLastContexts: (limit) => ipcRenderer.invoke('debug:lastContexts', limit || 15),
  getProvidersStatus: () => ipcRenderer.invoke('providers:status'),
  testProvider: (channel) => ipcRenderer.invoke('providers:test', channel),
  backfillEmbeddings: (payload) => ipcRenderer.invoke('memory:backfillEmbeddings', payload || {}),
  getSpaceState: () => ipcRenderer.invoke('space:state'),
  stepSpaceNow: () => ipcRenderer.invoke('space:stepNow'),
  testSpaceSvg: () => ipcRenderer.invoke('space:testSvg'),
  writeDiary: () => ipcRenderer.invoke('kawakaze:writeDiary'),
  getEvolve: () => ipcRenderer.invoke('evolve:get'),
  runEvolve: (payload) => ipcRenderer.invoke('evolve:run', payload || {}),
  dropEvolveItem: (section, id) => ipcRenderer.invoke('evolve:drop', { section, id }),
  rollbackEvolve: () => ipcRenderer.invoke('evolve:rollback'),
  refreshWeather: () => ipcRenderer.invoke('weather:refresh'),
  setApiKey: (payload) => ipcRenderer.invoke('chat:setKey', payload),
  togglePet: () => ipcRenderer.invoke('pet:toggle'),
  toggleRoom: () => ipcRenderer.invoke('room:toggle'),
  toggleGame: () => ipcRenderer.invoke('game:toggle'),
  getGamesStatus: () => ipcRenderer.invoke('games:status'),
  startGame: (payload) => ipcRenderer.invoke('games:start', payload || {}),
  stopGame: (payload) => ipcRenderer.invoke('games:stop', payload || {}),
  setGameConfig: (payload) => ipcRenderer.invoke('games:config', payload || {}),
  setStageMode: (on) => ipcRenderer.send('win:stageMode', !!on),
  copyMobileUrl: () => ipcRenderer.invoke('app:copyMobile'),
  minimize: () => ipcRenderer.send('win:minimize'),
  hideToTray: () => ipcRenderer.send('win:hide'),
  requestClose: () => ipcRenderer.send('win:requestClose'),
  quitApp: () => ipcRenderer.send('app:quit'),
  onEvent: (fn) => {
    const handler = (_e, ev) => fn(ev);
    ipcRenderer.on('daemon:event', handler);
    return () => ipcRenderer.removeListener('daemon:event', handler);
  },
  onPetStatus: (fn) => {
    const handler = (_e, on) => fn(on);
    ipcRenderer.on('pet:status', handler);
    return () => ipcRenderer.removeListener('pet:status', handler);
  },
  onRoomStatus: (fn) => {
    const handler = (_e, on) => fn(on);
    ipcRenderer.on('room:status', handler);
    return () => ipcRenderer.removeListener('room:status', handler);
  },
  onAskClose: (fn) => {
    const handler = () => fn();
    ipcRenderer.on('win:askClose', handler);
    return () => ipcRenderer.removeListener('win:askClose', handler);
  },
});
