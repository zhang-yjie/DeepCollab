                                                 
                                                           
                                                  
                                                        
const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('electronAPI', {
  winMinimize: () => ipcRenderer.invoke('win-minimize'),
  winMaximizeToggle: () => ipcRenderer.invoke('win-maximize-toggle'),
  winIsMaximized: () => ipcRenderer.invoke('win-is-maximized'),
  winClose: () => ipcRenderer.invoke('win-close'),
                                                 
  onMaximizedChanged: (cb) => {
    const listener = (_event, value) => cb(value)
    ipcRenderer.on('win-maximized-changed', listener)
    return () => ipcRenderer.removeListener('win-maximized-changed', listener)
  },
                                           
  pickDirectory: () => ipcRenderer.invoke('pick-directory'),
  openPath: (p) => ipcRenderer.invoke('open-path', p),
  openExternal: (url) => ipcRenderer.invoke('open-external', url),
                               
  restartBackend: () => ipcRenderer.invoke('restart-backend'),
  setNativeTheme: (pref) => ipcRenderer.invoke('set-native-theme', pref),
                                                    
  getBackendMode: () => ipcRenderer.invoke('get-backend-mode'),
  startScreenshot: () => ipcRenderer.invoke('screenshot-start'),
  onScreenshotCaptured: (cb) => {
    const listener = (_event, r) => cb(r)
    ipcRenderer.on('screenshot-captured', listener)
    return () => ipcRenderer.removeListener('screenshot-captured', listener)
  },
  getScreenshotShortcut: () => ipcRenderer.invoke('get-screenshot-shortcut'),
  getScreenshotShortcutInfo: () => ipcRenderer.invoke('get-screenshot-shortcut-info'),
  setScreenshotShortcut: (acc) => ipcRenderer.invoke('set-screenshot-shortcut', acc),
  onScreenshotShortcutChanged: (cb) => {
    const listener = (_event, info) => cb(info)
    ipcRenderer.on('screenshot-shortcut-changed', listener)
    return () => ipcRenderer.removeListener('screenshot-shortcut-changed', listener)
  },
                                                 
                                                           
  logToFile: (msg) => ipcRenderer.invoke('log-to-file', String(msg).slice(0, 500)),
  notifyTurnEnd: (payload) => ipcRenderer.invoke('notify-turn-end', payload),
  setTaskBadge: (payload) => ipcRenderer.invoke('set-task-badge', payload),
  onOpenConversation: (cb) => {
    const listener = (_event, convId) => cb(convId)
    ipcRenderer.on('open-conversation', listener)
    return () => ipcRenderer.removeListener('open-conversation', listener)
  },
  onTaskBadgeReset: (cb) => {
    const listener = () => cb()
    ipcRenderer.on('task-badge-reset', listener)
    return () => ipcRenderer.removeListener('task-badge-reset', listener)
  },
})
