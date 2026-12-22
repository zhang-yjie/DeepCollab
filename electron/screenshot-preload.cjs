const { contextBridge, ipcRenderer } = require('electron')

// 截图选区窗口专用桥（仅暴露本页需要的 3 个能力）
contextBridge.exposeInMainWorld('shotAPI', {
  onImage: (cb) => {
    const listener = (_event, url) => cb(url)
    ipcRenderer.on('screenshot-image', listener)
    return () => ipcRenderer.removeListener('screenshot-image', listener)
  },
  done: (rect) => ipcRenderer.send('screenshot-done', rect),
  cancel: () => ipcRenderer.send('screenshot-cancel'),
})
