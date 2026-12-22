import { useEffect } from 'react'
import { createStore, useStore } from './createStore'

export const activityStore = createStore<{ count: number }>({ count: 0 })

export function useActivityLabel(active: boolean): void {
  useEffect(() => {
    if (!active) return
    activityStore.set((s) => ({ count: s.count + 1 }))
    return () => activityStore.set((s) => ({ count: s.count - 1 }))
  }, [active])
}

export function useActivityCount(): number {
  return useStore(activityStore, (s) => s.count)
}
