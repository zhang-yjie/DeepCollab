                                             
                                                                
                                     
  
                                                                                   
                                                                     
                                                               
                                                               
                                                   
import { useSyncExternalStoreWithSelector } from 'use-sync-external-store/shim/with-selector'

export interface Store<T> {
  get: () => T
  set: (updater: Partial<T> | ((prev: T) => Partial<T>)) => void
  subscribe: (fn: () => void) => () => void
}

export function createStore<T>(initial: T): Store<T> {
  let state = initial
  const listeners = new Set<() => void>()

  const get = () => state

  const set = (updater: Partial<T> | ((prev: T) => Partial<T>)) => {
    const patch = typeof updater === 'function' ? (updater as (prev: T) => Partial<T>)(state) : updater
    state = { ...state, ...patch }
    listeners.forEach((fn) => fn())
  }

  const subscribe = (fn: () => void) => {
    listeners.add(fn)
    return () => listeners.delete(fn)
  }

  return { get, set, subscribe }
}

                                     
                                                
export function useStore<T, S>(store: Store<T>, selector: (state: T) => S): S {
  return useSyncExternalStoreWithSelector(
    store.subscribe,
    store.get,
    store.get,
    selector,
    Object.is,
  )
}
