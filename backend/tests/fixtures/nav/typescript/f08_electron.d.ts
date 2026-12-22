                                                                                
                                                                 
export interface ElectronAPI {
  winMinimize: () => Promise<void>
  winMaximizeToggle: () => Promise<void>
  winIsMaximized: () => Promise<boolean>
  winClose: () => Promise<void>
  onMaximizedChanged: (cb: (maximized: boolean) => void) => () => void
                                            
  pickDirectory: () => Promise<string | null>
  openPath: (p: string) => Promise<string>
                                                                   
  logToFile: (msg: string) => Promise<void>
}

declare global {
  interface Window {
    electronAPI: ElectronAPI
  }
}

export {}
