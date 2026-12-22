                                                              
                                                 
                                                                        
export const API_BASE = 'http://127.0.0.1:8765'

                                                              
                                                           
const DEFAULT_FETCH_TIMEOUT_MS = 15_000

                                                     
export function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  return fetch(`${API_BASE}${path}`, init?.signal ? init : { ...init, signal: AbortSignal.timeout(DEFAULT_FETCH_TIMEOUT_MS) })
}
