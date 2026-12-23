                                                                                
                                                                 
export interface ElectronAPI {
  winMinimize: () => Promise<void>
  winMaximizeToggle: () => Promise<void>
  winIsMaximized: () => Promise<boolean>
  winClose: () => Promise<void>
  onMaximizedChanged: (cb: (maximized: boolean) => void) => () => void
  onScreenshotCaptured: (cb: (r: { canceled?: boolean; imageDataUrl?: string; error?: string }) => void) => () => void
  getScreenshotShortcut: () => Promise<string | null>
  getScreenshotShortcutInfo: () => Promise<ShotShortcutInfo>
  setScreenshotShortcut: (acc: string | null) => Promise<ShotShortcutInfo & { ok: boolean; error?: string }>
  onScreenshotShortcutChanged: (cb: (info: ShotShortcutInfo) => void) => () => void
                                            
  pickDirectory: () => Promise<string | null>
  openPath: (p: string) => Promise<string>
  openExternal: (url: string) => Promise<'ok' | 'blocked'>
  startScreenshot: () => Promise<{ canceled?: boolean; imageDataUrl?: string; error?: string }>
                                                                   
  logToFile: (msg: string) => Promise<void>
  setNativeTheme: (pref: string) => Promise<void>
  notifyTurnEnd: (payload: { title: string; body: string; convId?: string }) => Promise<boolean>
  onOpenConversation: (cb: (convId: string) => void) => () => void
  setTaskBadge: (payload: { count: number; icon: string }) => Promise<boolean>
  onTaskBadgeReset: (cb: () => void) => () => void
}

// 全局截图快捷键状态：source=custom 用户自定义生效 | default Ctrl+Alt+A 生效 |
// fallback Ctrl+Alt+A 被占自动降级 | fallback-custom 自定义键启动时被占自动降级 | none 全部失败
export interface ShotShortcutInfo {
  active: string | null
  custom: string | null
  source: 'custom' | 'default' | 'fallback' | 'fallback-custom' | 'none'
  fallbackFrom: string | null
}

declare global {
  interface Window {
    electronAPI: ElectronAPI
  }
}

export {}
