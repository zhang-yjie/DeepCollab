                                                             
                                               
import { createStore, useStore } from './createStore'

export interface ConfirmRequest {
  id: number
  title: string
  message: string
                            
  danger?: boolean
  okText?: string
  cancelText?: string
  resolve: (ok: boolean) => void
}

                                     
                                                     
export interface ScenePickRequest {
  id: number
  scenes: { key: string; name: string; builtin: boolean }[]
  title?: string
  message?: string
  resolve: (key: string | null) => void
}

export type ToastKind = 'info' | 'success' | 'error'
export interface ToastItem {
  id: number
  kind: ToastKind
  text: string
}

interface DialogState {
  confirm: ConfirmRequest | null
  scenePick: ScenePickRequest | null
  toasts: ToastItem[]
}

export const dialogStore = createStore<DialogState>({ confirm: null, scenePick: null, toasts: [] })

let nextId = 1

                                                         
export function confirmDialog(opts: {
  title: string
  message: string
  danger?: boolean
  okText?: string
  cancelText?: string
}): Promise<boolean> {
  return new Promise((resolve) => {
                          
    const prev = dialogStore.get().confirm
    if (prev) prev.resolve(false)
    dialogStore.set({ confirm: { id: nextId++, ...opts, resolve } })
  })
}

                                           
                                                    
export function scenePickDialog(
  scenes: { key: string; name: string; builtin: boolean }[],
  opts?: { title?: string; message?: string },
): Promise<string | null> {
  return new Promise((resolve) => {
    const prev = dialogStore.get().scenePick
    if (prev) prev.resolve(null)
    dialogStore.set({ scenePick: { id: nextId++, scenes, ...opts, resolve } })
  })
}

export function resolveConfirm(ok: boolean) {
  const c = dialogStore.get().confirm
  if (!c) return
  c.resolve(ok)
  dialogStore.set({ confirm: null })
}

export function resolveScenePick(key: string | null) {
  const c = dialogStore.get().scenePick
  if (!c) return
  c.resolve(key)
  dialogStore.set({ scenePick: null })
}

                                  
export function toast(text: string, kind: ToastKind = 'info') {
  const id = nextId++
  dialogStore.set({ toasts: [...dialogStore.get().toasts, { id, kind, text }] })
  setTimeout(() => {
    dialogStore.set({ toasts: dialogStore.get().toasts.filter((t) => t.id !== id) })
  }, 3500)
}

export function useConfirm(): ConfirmRequest | null {
  return useStore(dialogStore, (s) => s.confirm)
}
export function useScenePick(): ScenePickRequest | null {
  return useStore(dialogStore, (s) => s.scenePick)
}
export function useToasts(): ToastItem[] {
  return useStore(dialogStore, (s) => s.toasts)
}
