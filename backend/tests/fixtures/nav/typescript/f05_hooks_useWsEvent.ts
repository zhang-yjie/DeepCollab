                                    
                                                            
import { useEffect } from 'react'
import { subscribeEvent } from './ws-manager'

type AnyPayload = Record<string, unknown>

export function useWsEvent<T = AnyPayload>(
  type: string,
  handler: (payload: T) => void,
  enabled = true,
): void {
  useEffect(() => {
    return subscribeEvent(type, (payload) => handler(payload as T), enabled)
                                                  
  }, [type, handler, enabled])
}
