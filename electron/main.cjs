                                                    
                                                                         
                                                                   
  
                                                                    
                                           
  
      
                                                                               
                                                                                 
                                                                           
  
                                                                     
                                                                 
  
                               
                                                              
                                                      
const { app, BrowserWindow, shell, ipcMain, dialog, session, desktopCapturer, screen, nativeImage, globalShortcut, nativeTheme, Notification, Menu } = require('electron')
const fs = require('fs')
const path = require('path')
const { spawn } = require('child_process')
const { fileURLToPath } = require('node:url')
const { buildContextMenuTemplate } = require('./context-menu.cjs')

if (!app.requestSingleInstanceLock()) {
  app.exit(0)
}

app.on('second-instance', () => {
  if (!mainWindow) return
  if (mainWindow.isMinimized()) mainWindow.restore()
  mainWindow.show()
  mainWindow.focus()
})

nativeTheme.themeSource = 'dark'
if (process.platform === 'win32') app.setAppUserModelId('Collab')

const DEV_URL = process.env.DEV_URL || 'http://localhost:5173'
                                                        
const isProd = process.argv.includes('--prod')
                                                     
const isSelfManagedBackend = process.argv.includes('--self-managed-backend')

const EXTERNAL_URL_RE = /^(https?|mailto):/i
async function openExternalUrl(url) {
  const s = String(url ?? '')
  if (!EXTERNAL_URL_RE.test(s)) return false
  try {
    await shell.openExternal(s)
    return true
  } catch {
    return false
  }
}

                          
let backendProcess = null
const PORTS_CFG = (() => {
  try {
    return JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'scripts', 'ports.json'), 'utf8'))
  } catch {
    return { dev: { backend: 8700 }, prod: { backend: 8765 } }
  }
})()
const backendPort = isProd ? PORTS_CFG.prod.backend : PORTS_CFG.dev.backend

                                                                        
                                                            
function getLocalTokenFile() {
  const dataDir = process.env.SUPERGUY_DATA_DIR || path.join(__dirname, '..', 'backend', 'data')
  return path.join(dataDir, 'local_token')
}
let _tokenCache = ''
function getLocalToken() {
  if (_tokenCache) return _tokenCache
  try {
    const tok = fs.readFileSync(getLocalTokenFile(), 'utf8').trim()
    if (tok) _tokenCache = tok
    return tok
  } catch {
    return '' // 后端未启动/文件未生成：本次请求不带 token，下次再读（WS 连接发生在用户点击连接后，后端早已就绪）
  }
}

                     
                                         
                                                         
                                                           
                                                        
                      
function elog(msg) {
  try {
    const p = path.join(__dirname, '..', 'logs', 'electron.log')
    fs.mkdirSync(path.dirname(p), { recursive: true })
    fs.appendFileSync(p, `${new Date().toISOString()} ${msg}\n`)
  } catch {
                    
  }
}

function createWindow() {
  const win = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 960,
    minHeight: 640,
    title: 'Deep Collab',
                                                    
                                                                        
    frame: false,
    backgroundColor: '#0f1013', // 与 --bg-deep 一致，避免无边框窗口加载白闪
    autoHideMenuBar: true,
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true,
                                                        
                                                           
                                               
      backgroundThrottling: false,
      preload: path.join(__dirname, 'preload.cjs'),
                                                                   
                                          
    },
  })

                                    
  const broadcastMaximized = () => {
    try {
      win.webContents.send('win-maximized-changed', win.isMaximized())
    } catch {
                   
    }
  }
  win.on('maximize', broadcastMaximized)
  win.on('unmaximize', broadcastMaximized)
  win.on('focus', () => {
    if (!taskBadgeActive) return
    taskBadgeActive = false
    try {
      win.setOverlayIcon(null, '')
      win.webContents.send('task-badge-reset')
    } catch {
    }
  })

                                             
  win.webContents.setWindowOpenHandler(({ url }) => {
    void openExternalUrl(url)
    return { action: 'deny' }
  })

  win.webContents.on('context-menu', (_event, params) => {
    const wc = win.webContents
    const template = buildContextMenuTemplate(params, {
      cut: () => wc.cut(),
      copy: () => wc.copy(),
      paste: () => wc.paste(),
    })
    if (!template) return
    Menu.buildFromTemplate(template).popup({ window: win })
  })

  const isAppUrl = (target) => {
    try {
      const cur = win.webContents.getURL()
      if (!cur) return false
      const t = new URL(target)
      const c = new URL(cur)
      if (t.protocol === 'file:') {
        return c.protocol === 'file:' && fileURLToPath(t).toLowerCase() === fileURLToPath(c).toLowerCase()
      }
      return t.origin === c.origin && t.pathname === c.pathname
    } catch {
      return false
    }
  }

  win.webContents.on('will-navigate', (event, url) => {
    if (isAppUrl(url)) return
    event.preventDefault()
    void openExternalUrl(url)
  })

  if (isProd) {
    win.loadFile(path.join(__dirname, '..', 'dist', 'index.html'))
  } else {
                                                       
                                                       
                                                           
    const checkBlank = () => {
      try {
        win.webContents.executeJavaScript('document.body && document.body.innerText.trim().length')
          .then((n) => { if (!n) setTimeout(() => { win.reload(); checkBlank() }, 1500) })
          .catch(() => undefined)
      } catch {              }
    }
    const tryLoadDev = (attempt = 0) => {
      win.loadURL(DEV_URL)
        .then(() => {
                                                
          setTimeout(checkBlank, 3000)
        })
        .catch(() => {
          setTimeout(() => tryLoadDev(attempt + 1), 1000)
        })
    }
                                    
    const waitServer = (attempt = 0) => {
      const probe = require('node:http')
      const req = probe.get(DEV_URL, (res) => {
        res.resume()
        tryLoadDev()
      })
      req.on('error', () => {
        if (attempt > 60) {
          console.error('[app] dev server 长时间未就绪，请检查 vite 是否正常启动（端口 5173 被占？）')
          return
        }
        setTimeout(() => waitServer(attempt + 1), 1000)
      })
      req.setTimeout(3000, () => req.destroy())
    }
    waitServer()
                                        
    win.webContents.on('did-fail-load', (_e, code, desc) => {
      if (!isProd && code !== -3) {                              
        console.error(`[app] load failed (${code}: ${desc}), retrying…`)
        setTimeout(() => tryLoadDev(), 1500)
      }
    })
  }
                                            
                                                                      
                                                           
                              
                                                          
  mainWindow = win
  win.webContents.on('render-process-gone', (_e, details) => {
    elog(`[ws-diagnose] render-process-gone reason=${details?.reason || '?'} exitCode=${details?.exitCode ?? '?'}（渲染进程${details?.reason === 'oom' ? '内存溢出' : details?.reason === 'crashed' ? '崩溃' : details?.reason === 'killed' ? '被系统杀死' : '异常退出'}，WS 心跳将停止）`)
  })
  win.webContents.on('unresponsive', () => {
    elog('[ws-diagnose] renderer unresponsive（渲染进程无响应，心跳可能停摆 → 后端 ping 超时断开）')
  })
  win.webContents.on('responsive', () => {
    elog('[ws-diagnose] renderer responsive（渲染进程恢复）')
  })
  win.on('closed', () => {
    elog('[ws-diagnose] window closed（用户关闭窗口 → 前端 WS 主动断开）')
    if (mainWindow === win) mainWindow = null
  })
  return win
}

app.whenReady().then(() => {
  // Electron-only：给所有发往本机后端的请求注入 X-Local-Token（覆盖 REST fetch 与 WS 握手）。
  // 浏览器网页无法读取 local_token 文件 → 后端校验不通过，浏览器形态访问被彻底关闭。
  session.defaultSession.webRequest.onBeforeSendHeaders(
    { urls: [`http://127.0.0.1:${backendPort}/*`, `ws://127.0.0.1:${backendPort}/*`] },
    (details, callback) => {
      const tok = getLocalToken()
      if (tok) details.requestHeaders['X-Local-Token'] = tok
      callback({ requestHeaders: details.requestHeaders })
    }
  )
  createWindow()
  registerShotShortcut()
  // macOS 惯例：Dock 点击无窗口时重建
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow()
  })
})

// 全平台：关窗即退出（含 macOS，保持简单；dev 模式下 Ctrl+C concurrently 一并退出）
app.on('window-all-closed', () => {
  app.quit()
})

// ── 自绘标题栏窗口控制 IPC（preload 桥 → 前端 TitleBar 按钮）──
ipcMain.handle('win-minimize', (e) => {
  BrowserWindow.fromWebContents(e.sender)?.minimize()
})
ipcMain.handle('win-maximize-toggle', (e) => {
  const w = BrowserWindow.fromWebContents(e.sender)
  if (!w) return
  if (w.isMaximized()) w.unmaximize()
  else w.maximize()
})
ipcMain.handle('win-is-maximized', (e) => BrowserWindow.fromWebContents(e.sender)?.isMaximized() ?? false)
ipcMain.handle('win-close', (e) => {
  BrowserWindow.fromWebContents(e.sender)?.close()
})
ipcMain.handle('set-native-theme', (_e, pref) => {
  nativeTheme.themeSource = pref === 'light' ? 'light' : 'dark'
})

let lastTurnNotification = null

ipcMain.handle('notify-turn-end', (_e, payload) => {
  try {
    if (!Notification.isSupported()) return false
    if (shotWin && !shotWin.isDestroyed()) return false
    const w = mainWindow
    if (w && !w.isDestroyed() && w.isFocused()) return false
    const p = payload || {}
    const title = String(p.title || 'Collab').slice(0, 80)
    const body = String(p.body || '').slice(0, 200)
    const convId = typeof p.convId === 'string' ? p.convId : ''
    const notification = new Notification({ title, body, timeoutType: 'never' })
    notification.on('click', () => {
      const target = mainWindow
      if (!target || target.isDestroyed()) return
      if (target.isMinimized()) target.restore()
      target.show()
      target.focus()
      if (convId) {
        try { target.webContents.send('open-conversation', convId) } catch { /* ignore */ }
      }
    })
    lastTurnNotification = notification
    notification.show()
    return true
  } catch (err) {
    elog(`[notify] 任务结束通知失败: ${err && err.message ? err.message : err}`)
    return false
  }
})

ipcMain.handle('set-task-badge', (e, payload) => {
  if (process.platform !== 'win32') return false
  const w = BrowserWindow.fromWebContents(e.sender) ?? mainWindow
  if (!w || w.isDestroyed()) return false
  const p = payload || {}
  const count = Math.max(0, Number(p.count) || 0)
  if (count <= 0) {
    taskBadgeActive = false
    w.setOverlayIcon(null, '')
    return true
  }
  const img = nativeImage.createFromDataURL(String(p.icon || ''))
  if (img.isEmpty()) return false
  taskBadgeActive = true
  w.setOverlayIcon(img, `${count} 条未读`)
  return true
})

// v3.71：渲染进程日志落盘（断线排查）——ws-manager onclose 的 close code 等
// 经 preload 桥转到这里，与主进程事件（render-process-gone 等）写入同一
// logs/electron.log，对照后端 deep_collab.log 判定断线谁先发。
ipcMain.handle('log-to-file', (_e, msg) => {
  elog(`[renderer] ${String(msg ?? '').slice(0, 500)}`)
})

ipcMain.handle('open-path', async (_e, p) => {
  try {
    return await shell.openPath(String(p))
  } catch (err) {
    return String(err?.message || err)
  }
})

ipcMain.handle('open-external', async (_e, url) => ((await openExternalUrl(url)) ? 'ok' : 'blocked'))

                                        
                                                   
ipcMain.handle('pick-directory', async (e) => {
  const win = BrowserWindow.fromWebContents(e.sender) ?? undefined
  const r = await dialog.showOpenDialog(win, {
    title: '选择项目工作目录',
    properties: ['openDirectory', 'createDirectory'],
  })
  return r.canceled || r.filePaths.length === 0 ? null : r.filePaths[0]
})

// ── 应用内截图（微信式：输入框按钮 / Ctrl+Shift+S → 全屏框选 → 图片进输入框）──
// 流程：desktopCapturer 捕获光标所在显示器 → 全屏置顶透明窗口显示快照供拖拽框选
// → 选区页回传矩形（窗口逻辑坐标）→ 按比例换算缩略图物理像素 → nativeImage 裁剪 → dataURL。
let mainWindow = null
let taskBadgeActive = false
let shotWin = null
let shotResolve = null
let shotMeta = null // { imageDataUrl, imgW, imgH, bounds }

function settleShot(result) {
  const r = shotResolve
  shotResolve = null
  if (r) r(result)
}

function closeShotWin() {
  if (shotWin && !shotWin.isDestroyed()) shotWin.destroy()
  shotWin = null
}

async function startScreenshot() {
  if (shotWin && !shotWin.isDestroyed()) return { error: '已有截图正在进行，请先完成或取消' }
  try {
    const cursorPoint = screen.getCursorScreenPoint()
    const display = screen.getDisplayNearestPoint(cursorPoint)
    // 按显示器物理分辨率请求快照：请求框过大会被上行放大（曾实测 8192×4608 的无谓放大），
    // 物理分辨率即 1:1 原图，清晰且省内存。
    const physSize = {
      width: Math.max(1, Math.round(display.size.width * display.scaleFactor)),
      height: Math.max(1, Math.round(display.size.height * display.scaleFactor)),
    }
    const sources = await desktopCapturer.getSources({
      types: ['screen'],
      thumbnailSize: physSize,
    })
    const source = sources.find((s) => String(s.display_id) === String(display.id)) || sources[0]
    if (!source || source.thumbnail.isEmpty()) {
      return { error: '屏幕捕获失败，请检查系统的屏幕录制权限' }
    }
    const imageDataUrl = source.thumbnail.toDataURL()
    const imgSize = source.thumbnail.getSize()
    const bounds = display.bounds

    return await new Promise((resolve) => {
      shotResolve = resolve
      shotMeta = { imageDataUrl, imgW: imgSize.width, imgH: imgSize.height, bounds }
      const win = new BrowserWindow({
        x: bounds.x,
        y: bounds.y,
        width: bounds.width,
        height: bounds.height,
        frame: false,
        transparent: true,
        resizable: false,
        movable: false,
        skipTaskbar: true,
        hasShadow: false,
        fullscreenable: false,
        alwaysOnTop: true,
        webPreferences: {
          nodeIntegration: false,
          contextIsolation: true,
          sandbox: true,
          preload: path.join(__dirname, 'screenshot-preload.cjs'),
        },
      })
      shotWin = win
      // Windows 会把不可缩放窗口钳制到工作区（不含任务栏）：遮罩窗因此少一条底边，
      // 整屏快照被压扁显示、冻住的底栏悬在真实底栏上方（探针实测 resizable 前后切换等方案
      // 均无效，创建后显式 setBounds 是唯一能突破钳制的方案）。
      win.setBounds(bounds)
      win.setAlwaysOnTop(true, 'screen-saver')
      win.on('closed', () => {
        if (shotWin === win) shotWin = null
        settleShot({ canceled: true })
      })
      win.webContents.on('did-finish-load', () => {
        try { win.webContents.send('screenshot-image', imageDataUrl) } catch { /* ignore */ }
      })
      win.loadFile(path.join(__dirname, 'screenshot.html'))
        .then(() => {
          win.show()
          win.focus()
          // 裁剪映射以遮罩窗实际内容边界为准（防钳制/系统调整导致 display.bounds 与实际不符）
          try {
            if (shotMeta && shotWin === win) shotMeta.bounds = win.getContentBounds()
          } catch { /* ignore */ }
        })
        .catch((err) => {
          settleShot({ error: `截图窗口加载失败：${err.message}` })
          closeShotWin()
        })
    })
  } catch (err) {
    return { error: `截图失败：${err.message}` }
  }
}

ipcMain.handle('screenshot-start', () => startScreenshot())

ipcMain.on('screenshot-done', (_e, rect) => {
  const meta = shotMeta
  shotMeta = null
  if (!meta || !rect || typeof rect.x !== 'number' || typeof rect.y !== 'number' ||
      typeof rect.width !== 'number' || typeof rect.height !== 'number') {
    closeShotWin()
    settleShot({ canceled: true })
    return
  }
  try {
    const img = nativeImage.createFromDataURL(meta.imageDataUrl)
    // 选区为遮罩窗内容区逻辑像素，快照为显示器物理像素：按实际内容边界比例换算后裁剪（防缩放假象）
    const sx = meta.imgW / meta.bounds.width
    const sy = meta.imgH / meta.bounds.height
    let x = Math.round(rect.x * sx)
    let y = Math.round(rect.y * sy)
    let w = Math.round(rect.width * sx)
    let h = Math.round(rect.height * sy)
    x = Math.max(0, Math.min(x, meta.imgW - 1))
    y = Math.max(0, Math.min(y, meta.imgH - 1))
    w = Math.max(1, Math.min(w, meta.imgW - x))
    h = Math.max(1, Math.min(h, meta.imgH - y))
    const cropped = img.crop({ x, y, width: w, height: h })
    settleShot({ imageDataUrl: `data:image/png;base64,${cropped.toPNG().toString('base64')}` })
  } catch (err) {
    settleShot({ error: `截图处理失败：${err.message}` })
  } finally {
    closeShotWin()
  }
})

ipcMain.on('screenshot-cancel', () => {
  closeShotWin()
  settleShot({ canceled: true })
})

// 全局截图快捷键：注册链为「自定义（持久化）→ 默认 Ctrl+Alt+A → 兜底 Ctrl+Shift+S」。
// Windows 全局热键是排他资源（先注册者赢，输的静默失效），因此除先到先得外，
// 还要让冲突可见（source/fallbackFrom 推给前端提示）并支持用户自定义改键兜底。
// 任何时候按快捷键即框选截图，完成后把结果推给主窗口（渲染进程订阅后入队待发送）。
let shotShortcut = null // 当前实际生效的全局键（null=未注册任何键）
let shotShortcutInfo = { active: null, custom: null, source: 'none', fallbackFrom: null }

function shotShortcutFile() {
  const dataDir = process.env.SUPERGUY_DATA_DIR || path.join(__dirname, '..', 'backend', 'data')
  return path.join(dataDir, 'screenshot_shortcut.json')
}

function loadCustomShotShortcut() {
  try {
    const j = JSON.parse(fs.readFileSync(shotShortcutFile(), 'utf8'))
    return typeof j.custom === 'string' && j.custom.trim() ? j.custom.trim() : null
  } catch {
    return null
  }
}

function saveCustomShotShortcut(acc) {
  try {
    fs.mkdirSync(path.dirname(shotShortcutFile()), { recursive: true })
    fs.writeFileSync(shotShortcutFile(), JSON.stringify({ custom: acc }, null, 2))
  } catch { /* 持久化失败不阻塞功能，仅本次会话内生效 */ }
}

function broadcastShotShortcut() {
  try {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('screenshot-shortcut-changed', shotShortcutInfo)
    }
  } catch { /* ignore */ }
}

function setShotShortcutState(state) {
  shotShortcut = state.active
  shotShortcutInfo = state
  elog(`[screenshot] global shortcut active=${state.active || '无'} source=${state.source}${state.fallbackFrom ? `（${state.fallbackFrom} 被占用，自动降级）` : ''}`)
  broadcastShotShortcut()
}

function triggerGlobalScreenshot() {
  startScreenshot().then((r) => {
    if (!r || r.canceled) return
    try {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send('screenshot-captured', r)
      }
    } catch { /* ignore */ }
  }).catch(() => { /* ignore */ })
}
function registerShotShortcut() {
  const custom = loadCustomShotShortcut()
  const chain = [
    ...(custom ? [{ acc: custom, kind: 'custom' }] : []),
    { acc: 'Ctrl+Alt+A', kind: 'default' },
    { acc: 'Ctrl+Shift+S', kind: 'fallback' },
  ]
  for (const item of chain) {
    let ok = false
    try { ok = globalShortcut.register(item.acc, triggerGlobalScreenshot) } catch { /* 无效组合，尝试下一个 */ }
    if (!ok) continue
    if (item.kind === 'custom') {
      setShotShortcutState({ active: item.acc, custom, source: 'custom', fallbackFrom: null })
    } else if (custom) {
      setShotShortcutState({ active: item.acc, custom, source: 'fallback-custom', fallbackFrom: custom })
    } else if (item.kind === 'default') {
      setShotShortcutState({ active: item.acc, custom: null, source: 'default', fallbackFrom: null })
    } else {
      setShotShortcutState({ active: item.acc, custom: null, source: 'fallback', fallbackFrom: 'Ctrl+Alt+A' })
    }
    return shotShortcut
  }
  setShotShortcutState({ active: null, custom, source: 'none', fallbackFrom: custom || 'Ctrl+Alt+A' })
  return null
}
ipcMain.handle('get-screenshot-shortcut', () => shotShortcut)
ipcMain.handle('get-screenshot-shortcut-info', () => shotShortcutInfo)
// 设置自定义快捷键（acc=null 恢复默认链）。实时校验：注册失败当场报错且现状不变。
ipcMain.handle('set-screenshot-shortcut', (_e, acc) => {
  const next = typeof acc === 'string' && acc.trim() ? acc.trim() : null
  if (next) {
    if (next === shotShortcut) {
      saveCustomShotShortcut(next)
      setShotShortcutState({ active: next, custom: next, source: 'custom', fallbackFrom: null })
      return { ok: true, ...shotShortcutInfo }
    }
    let ok = false
    let invalid = false
    try { ok = globalShortcut.register(next, triggerGlobalScreenshot) } catch { invalid = true }
    if (!ok) {
      const error = invalid
        ? `「${next}」不是有效的快捷键格式`
        : `「${next}」已被其他应用占用，请换一个组合`
      elog(`[screenshot] set custom shortcut failed: ${next} ${invalid ? '(invalid)' : '(in use)'}`)
      return { ok: false, error, ...shotShortcutInfo }
    }
    // 新键已到手，再解绑旧键完成切换（避免切换瞬间出现无全局键的空窗）
    if (shotShortcut) {
      try { globalShortcut.unregister(shotShortcut) } catch { /* ignore */ }
    }
    saveCustomShotShortcut(next)
    setShotShortcutState({ active: next, custom: next, source: 'custom', fallbackFrom: null })
    return { ok: true, ...shotShortcutInfo }
  }
  // 恢复默认：解绑当前键并清除持久化，重走默认注册链
  if (shotShortcut) {
    try { globalShortcut.unregister(shotShortcut) } catch { /* ignore */ }
  }
  shotShortcut = null
  saveCustomShotShortcut(null)
  registerShotShortcut()
  return { ok: true, ...shotShortcutInfo }
})

                                                                          
                             
                                                                          

function checkPort(port) {
  return new Promise((resolve) => {
    const net = require('net')
    const tester = net.createServer()
    tester.once('error', () => resolve(false))
    tester.once('listening', () => { tester.close(); resolve(true) })
    tester.listen(port, '127.0.0.1')
  })
}

function startBackend() {
  let pythonCmd = process.platform === 'win32' ? 'python' : 'python3'
  const bundledPython = path.join(__dirname, '..', 'python', 'python.exe')
  if (fs.existsSync(bundledPython)) {
    pythonCmd = bundledPython
  }
  backendProcess = spawn(pythonCmd, [
    '-m', 'uvicorn', 'backend.main:app',
    '--host', '127.0.0.1',
    '--port', backendPort.toString()
  ], {
    cwd: path.join(__dirname, '..'),
    stdio: ['pipe', 'pipe', 'pipe'],
    env: { ...process.env }
  })

  backendProcess.stdout.on('data', (data) => {
    console.log(`[backend] ${data}`)
    logBackend(data)
  })

  backendProcess.stderr.on('data', (data) => {
    console.error(`[backend] ${data}`)
    logBackend(data)
  })

  backendProcess.on('exit', (code) => {
    console.log(`[backend] exited with code ${code}`)
    backendProcess = null
  })

  backendProcess.on('error', (err) => {
    console.error('[app] spawn python failed:', err.message)
    logBackend(`[app] spawn python failed: ${err.message}\n`)
  })

  return waitForHealth()
}

function logBackend(text) {
  try {
    const p = path.join(__dirname, '..', 'logs', 'backend.log')
    fs.mkdirSync(path.dirname(p), { recursive: true })
    fs.appendFileSync(p, text)
  } catch { /* ignore */ }
}

function waitForHealth() {
  const http = require('node:http')
  return new Promise((resolve, reject) => {
    let attempts = 0
    let settled = false
    const fail = (msg) => {
      if (!settled) { settled = true; reject(new Error(msg)) }
    }
    const onExit = (code) => fail(`后端进程退出（code ${code}），日志：logs/backend.log`)
    if (backendProcess) backendProcess.once('exit', onExit)
    const probe = () => {
      if (settled) return
      const token = getLocalToken()
      const req = http.get({
        hostname: '127.0.0.1', port: backendPort, path: '/api/health',
        headers: token ? { 'X-Local-Token': token } : {}
      }, (res) => {
        if (res.statusCode === 200) {
          res.resume()
          settled = true
          if (backendProcess) backendProcess.removeListener('exit', onExit)
          resolve()
          return
        }
        res.resume()
        if (++attempts < 30) setTimeout(probe, 1000)
        else fail('后端健康检查超时（首次启动杀毒扫描可能较慢），日志：logs/backend.log')
      })
      req.on('error', () => {
        if (++attempts < 30) setTimeout(probe, 1000)
        else fail(`后端启动失败：无法连接 127.0.0.1:${backendPort}，日志：logs/backend.log`)
      })
      req.setTimeout(2000, () => req.destroy())
    }
    probe()
  })
}

function stopBackend() {
  return new Promise((resolve) => {
    if (!backendProcess) return resolve()
    const pid = backendProcess.pid
    let resolved = false
    backendProcess.on('exit', () => {
      if (!resolved) { resolved = true; resolve() }
    })

    if (process.platform === 'win32') {
      try { require('child_process').execSync(`taskkill /PID ${pid} /T`) }
      catch { /* 进程可能已退出 */ }
    } else {
      backendProcess.kill('SIGTERM')
    }
    // 5s 后强制 kill 兜底
    setTimeout(() => {
      if (backendProcess && !resolved) {
        if (process.platform === 'win32') {
          try { require('child_process').execSync(`taskkill /PID ${pid} /T /F`) } catch {}
        } else {
          backendProcess.kill('SIGKILL')
        }
        resolved = true
        resolve()
      }
    }, 5000)
  })
}

// 重启 IPC（前端 window.electronAPI.restartBackend() 调用）
// v3.55：任意启动模式可用——先停托管进程，再清 8765 端口（外部/残留 uvicorn），
// 等待端口释放后由 Electron 拉起新后端（此后 Electron 接管生命周期，随应用退出）。
ipcMain.handle('restart-backend', async () => {
  const { execSync } = require('child_process')
  try {
    await stopBackend()
    // 端口被占用（外部启动的 uvicorn / 残留进程）→ 仅清后端端口，不动 vite 5173
    if (!(await checkPort(backendPort))) {
      try {
        execSync(`node scripts/kill_ports.mjs ${backendPort}`, { cwd: path.join(__dirname, '..'), stdio: 'ignore' })
      } catch {
        /* 清理失败继续尝试 */
      }
    }
    // 等待端口释放（最多 10s）
    for (let i = 0; i < 20; i++) {
      if (await checkPort(backendPort)) break
      await new Promise((r) => setTimeout(r, 500))
    }
    if (!(await checkPort(backendPort))) {
      return { success: false, error: `端口 ${backendPort} 未能释放，请手动重启应用` }
    }
    await startBackend()
    return { success: true }
  } catch (err) {
    console.error('[app] restart-backend failed:', err.message)
    return { success: false, error: err.message }
  }
})

// 查询后端管理模式 IPC
ipcMain.handle('get-backend-mode', () => {
  return { selfManaged: isSelfManagedBackend }
})

// 自我管理模式：Electron 启动时同时拉起后端
if (isSelfManagedBackend) {
  app.on('ready', () => {
    console.log('[app] self-managed backend mode: starting backend...')
    startBackend().then(() => {
      console.log('[app] backend started (self-managed)')
    }).catch((err) => {
      console.error('[app] backend start failed:', err.message)
      dialog.showErrorBox('Deep Collab 后端启动失败', `${err.message}\n\n请检查后重试。`)
    })
  })
}

// 退出时清理后端进程：同步强杀进程树 + 清 8765 端口残留，关窗即彻底退出。
// 注意：before-quit 的 async handler 不会被 Electron 等待，原实现 await stopBackend()
// 时主进程已先退出，温和 taskkill（无 /F）杀不掉 uvicorn，5s 兜底强杀来不及执行
// → python 变孤儿进程残留锁文件（覆盖压缩包失败的根因）。
let _quitCleaned = false
app.on('before-quit', (event) => {
  if (_quitCleaned) return
  _quitCleaned = true
  try { globalShortcut.unregisterAll() } catch { /* ignore */ }
  event.preventDefault()
  try {
    const { spawnSync } = require('child_process')
    const os = require('os')
    const tok = getLocalToken()
    const cfgPath = path.join(os.tmpdir(), `dc-flush-${Date.now()}.cfg`)
    if (tok) fs.writeFileSync(cfgPath, `header = "X-Local-Token: ${tok}"\n`, 'utf8')
    spawnSync('curl', ['-s', '-m', '3', '-X', 'POST'].concat(tok ? ['--config', cfgPath] : [], [`http://127.0.0.1:${backendPort}/api/shutdown-flush`]), { timeout: 5000, stdio: 'ignore' })
    try { fs.unlinkSync(cfgPath) } catch { }
  } catch { }
  const { execSync } = require('child_process')
  try {
    if (backendProcess && backendProcess.pid) {
      if (process.platform === 'win32') {
        try { execSync(`taskkill /PID ${backendProcess.pid} /T /F`, { stdio: 'ignore' }) } catch { /* 已退出 */ }
      } else {
        try { backendProcess.kill('SIGKILL') } catch { /* 已退出 */ }
      }
      backendProcess = null
    }
    // 外部/孤儿 uvicorn 不在 backendProcess 跟踪内，按端口兜底清掉（后端端口为本应用专用）
    if (process.platform === 'win32') {
      try {
        execSync(`node scripts/kill_ports.mjs ${backendPort}`, {
          cwd: path.join(__dirname, '..'),
          stdio: 'ignore',
          timeout: 8000,
        })
      } catch { /* 清理失败不影响退出 */ }
    }
  } catch { /* ignore */ }
  app.exit(0)
})
