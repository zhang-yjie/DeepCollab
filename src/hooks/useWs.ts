                                  
import { useSyncExternalStore } from 'react'
import {
  connect,
  disconnect,
  getWsStatus,
  subscribeStatus,
  type WsStatus,
} from './ws-manager'

export interface UseWsResult {
  status: WsStatus
  connect: (url: string) => void
  disconnect: () => void
}

export function useWs(): UseWsResult {
  const status = useSyncExternalStore(subscribeStatus, getWsStatus)
  return { status, connect, disconnect }
}
