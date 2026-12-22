import { createStore, useStore } from './createStore'
import { apiFetch } from '../api'
import type { CollabSnapshot, CollabStatusResponse } from '../types'

export interface CollabConvState {
  snapshot: CollabSnapshot | null
  active: boolean
  loading: boolean
  error: string
}

export const collabStore = createStore<Record<string, CollabConvState>>({})

function blank(): CollabConvState {
  return { snapshot: null, active: false, loading: false, error: '' }
}

export function fetchCollabStatus(convId: string): Promise<void> {
  if (!convId) return Promise.resolve()
  collabStore.set((prev) => ({
    ...prev,
    [convId]: { ...(prev[convId] ?? blank()), loading: true },
  }))
  return Promise.resolve(apiFetch(`/api/collab/status?conversation_id=${encodeURIComponent(convId)}`))
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null)
    .then((data: CollabStatusResponse | null) => {
      collabStore.set((prev) => ({
        ...prev,
        [convId]: {
          snapshot: data?.snapshot ?? null,
          active: data?.active === true,
          loading: false,
          error: data?.error ?? '',
        },
      }))
    })
}

export function collabEventToStore(ev: { conversation_id?: string }) {
  const convId = ev.conversation_id ?? ''
  if (!convId) return
  // 技能状态变化 → 重新拉取快照（服务端为唯一状态源，事件仅作刷新信号）
  void fetchCollabStatus(convId)
}

export function useCollabConvState(convId: string): CollabConvState {
  return useStore(collabStore, (s) => s[convId] ?? blank())
}

export function clearCollabState(convId: string) {
  collabStore.set((prev) => {
    const next = { ...prev }
    delete next[convId]
    return next
  })
}
