const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('kawakazeRoom', {
  getAssets: (knownHashes) => ipcRenderer.invoke('world:assets', knownHashes || null),
  updateLayout: (patch) => ipcRenderer.invoke('world:layout', patch),
  regenerateAsset: (payload) => ipcRenderer.invoke('world:regenerate', payload),
  stepSpaceNow: () => ipcRenderer.invoke('space:stepNow'),
  getSomatic: () => ipcRenderer.invoke('space:somatic'),
  touchSpace: (action) => ipcRenderer.invoke('space:touch', {
    source: 'room',
    action: action === 'poke' ? 'poke' : 'pat',
  }),
  onEvent: (fn) => {
    const handler = (_e, ev) => fn(ev);
    ipcRenderer.on('daemon:event', handler);
    return () => ipcRenderer.removeListener('daemon:event', handler);
  },
  minimize: () => ipcRenderer.send('room:minimize'),
  close: () => ipcRenderer.send('room:close'),
});
