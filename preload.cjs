// Restricted bridge between the studio page and the desktop app. The page gets the address and per-launch
// access token of the app's own OCR engine and nothing else: no Node, no file system, no arbitrary IPC.
const { contextBridge, ipcRenderer } = require('electron');

const config = ipcRenderer.sendSync('medintel:config') || {};

contextBridge.exposeInMainWorld('medintel', Object.freeze({
  desktop: true,
  apiBase: typeof config.apiBase === 'string' ? config.apiBase : null,
  token: typeof config.token === 'string' ? config.token : null,
  managed: Boolean(config.managed),
  restartEngine: () => ipcRenderer.invoke('medintel:restart-engine'),
}));
