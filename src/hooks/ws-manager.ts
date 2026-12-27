                                     
                                                 
                                     
                                                         
                                                
                                                     
                                                         
                                      
                                         

import { apiFetch } from '../api'

export type WsStatus = 'idle' | 'connecting' | 'open' | 'closed' | 'error'

type AnyPayload = Record<string, unknown>
type StatusListener = () => void
type EventListener = (payload: AnyPayload) => void

let ws: WebSocket | null = null
let url = ''
let status: WsStatus = 'idle'
let retryCount = 0
let userClosed = false
let retryTimer: ReturnType<typeof setTimeout> | null = null
let heartbeatTimer: ReturnType<typeof setInterval> | null = null

                                                       
                                              
                      
let pendingQueue: AnyPayload[] = []
const PENDING_MAX = 20               

const statusListeners = new Set<StatusListener>()
const eventListeners = new Map<string, Set<EventListener>>()

                                                       
                                             
              
let lastSeq = 0
let lastEpoch = 0
                                        
let replaying = false
let replayQueue: AnyPayload[] = []
let replayQueueOverflowWarned = false
const REPLAY_QUEUE_MAX = 1000                         
const REPLAY_FETCH_TIMEOUT_MS = 10000                                    

function setStatus(next: WsStatus) {
  if (status === next) return
  status = next
  statusListeners.forEach((fn) => fn())
}

                                  
function dispatchPayload(payload: AnyPayload) {
  const type = String(payload.type ?? '')
  if (!type) return
  const set = eventListeners.get(type)
  if (set) set.forEach((fn) => fn(payload))
                              
  if (!eventListeners.has(type)) {
    console.warn(`[ws] 未注册事件类型: ${type}`)
  }
}

function handleMessage(raw: string) {
  let payload: AnyPayload
  try {
    payload = JSON.parse(raw)
  } catch {
    return               
  }
  const seq = Number(payload._seq ?? 0)
  if (seq > lastSeq) lastSeq = seq
  const epoch = Number(payload._epoch ?? 0)
  if (epoch > 0) {
    if (lastEpoch > 0 && epoch !== lastEpoch) {
                                          
                                                 
      lastSeq = 0
    }
    lastEpoch = epoch
  }
  if (replaying) {
                                     
                                            
    if (replayQueue.length < REPLAY_QUEUE_MAX) {
      replayQueue.push(payload)
    } else if (!replayQueueOverflowWarned) {
      replayQueueOverflowWarned = true
      console.warn('[ws] 断线补拉实时事件队列溢出（重放异常挂起），丢弃最晚到达的事件')
    }
    return
  }
  dispatchPayload(payload)
}

   
                                      
                                             
                                    
   
async function replayMissed() {
                                          
                                                        
                     
  if ((lastSeq <= 0 && lastEpoch <= 0) || replaying) return
  replaying = true
                                              
                                         
                                                
                                                   
                                                   
                                         
  let dispatchedSeq = 0
  let midRestart = false                                    
  try {
                                           
                                                      
    const deadline = Date.now() + 1000
    while (eventListeners.size === 0 && Date.now() < deadline) {
      await new Promise((res) => setTimeout(res, 50))
    }
    const afterSeq = lastSeq                         
    const reqEpoch = lastEpoch
                                                       
    const r = await apiFetch(`/api/ws/replay?after=${afterSeq}&epoch=${reqEpoch}`, {
      signal: AbortSignal.timeout(REPLAY_FETCH_TIMEOUT_MS),
    })
    if (!r.ok) return
    const data = (await r.json()) as { events?: AnyPayload[]; next_seq?: number; epoch?: number; truncated?: boolean }
    const respEpoch = Number(data.epoch ?? 0)
                                           
                                                  
                                                         
    const epochChanged = respEpoch > 0 && reqEpoch > 0 && respEpoch !== reqEpoch
    if (data.truncated || epochChanged) {
                                              
                                               
                                                  
      lastEpoch = respEpoch
      lastSeq = Number(data.next_seq ?? 0)
      console.warn('[ws] 断线补拉断层（后端重启或缓冲淘汰），触发会话状态全量刷新')
      dispatchPayload({ type: 'replay_gap' })
      dispatchedSeq = lastSeq                    
    } else {
      dispatchedSeq = afterSeq                           
    }
    for (const ev of data.events ?? []) {
      const evEpoch = Number(ev._epoch ?? 0)
      if (evEpoch > 0 && lastEpoch > 0 && evEpoch !== lastEpoch) {
                                        
                                                 
                                           
        midRestart = true
        lastSeq = 0
        console.warn('[ws] 重放期间后端重启，丢弃过期快照并触发会话状态全量刷新')
        dispatchPayload({ type: 'replay_gap' })
        break
      }
      const seq = Number(ev._seq ?? 0)
      if (seq > dispatchedSeq) dispatchedSeq = seq
      if (evEpoch > 0) lastEpoch = evEpoch
      dispatchPayload(ev)
    }
                                                   
                                              
                                                   
    if (!midRestart) lastSeq = Math.max(lastSeq, dispatchedSeq)
  } catch (e) {
    console.warn(`[ws] 断线补拉失败（保留游标，下次重连再试）: ${e}`)
  } finally {
    replaying = false
                                         
                                          
                                                
                                                        
    const queued = replayQueue
    replayQueue = []
    for (const p of queued) {
      const seq = Number(p._seq ?? 0)
      if (midRestart || seq > dispatchedSeq) {
        dispatchPayload(p)
        if (seq > lastSeq) lastSeq = seq
      }
    }
  }
}

function scheduleReconnect() {
  if (userClosed || !url) return
  retryCount += 1
  const delay = Math.min(1000 * 2 ** retryCount, 30000)               
  retryTimer = setTimeout(() => connect(url, { resetBackoff: false }), delay)
}

function startHeartbeat() {
  stopHeartbeat()
                                                      
                                                      
  heartbeatTimer = setInterval(() => {
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ type: 'ping', ts: Date.now() }))
      } catch {
                                      
        try {
          ws.close()
        } catch {
                  
        }
      }
    }
  }, 25000)
}

function stopHeartbeat() {
  if (heartbeatTimer) {
    clearInterval(heartbeatTimer)
    heartbeatTimer = null
  }
}

export function connect(target: string, opts?: { resetBackoff?: boolean }) {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return
  }
  url = target
  userClosed = false
                                                         
                                                    
                                  
  if (opts?.resetBackoff !== false) {
    retryCount = 0
  }
  setStatus('connecting')
  ws = new WebSocket(target)
  ws.onopen = () => {
    retryCount = 0
    setStatus('open')
    flushPending()                           
    startHeartbeat()
    void replayMissed()                              
  }
  ws.onmessage = (ev) => handleMessage(String(ev.data))
  ws.onerror = () => {
    if (status !== 'open') setStatus('error')
  }
  ws.onclose = (ev) => {
                                                             
    const reason = String(ev?.reason ?? '').slice(0, 200)
    console.info(
      `[ws] 连接关闭 code=${ev?.code ?? 0} wasClean=${ev?.wasClean ?? false} reason=${reason || '(空)'} ` +
        `重连尝试=${retryCount}`,
    )
    logToFile(
      `[ws-diagnose] ws close code=${ev?.code ?? 0} wasClean=${ev?.wasClean ?? false} reason=${reason || '(空)'} ` +
        `重连尝试=${retryCount} userClosed=${userClosed}`,
    )
    ws = null
    setStatus('closed')
    stopHeartbeat()
    scheduleReconnect()                                
  }
}

/**
 * v3.71：断线排查落盘——ws onclose code 等经 preload 桥转主进程写入
 * logs/electron.log（渲染进程 console 在崩溃/关窗后丢失，落盘才能对照后端日志
 * 判定谁先断）。vitest/无 electronAPI 环境静默跳过。
 */
function logToFile(msg: string) {
  try {
    if (typeof window !== 'undefined' && window.electronAPI?.logToFile) {
      void window.electronAPI.logToFile(msg)
    }
  } catch {
    /* 落盘失败不影响主流程 */
  }
}

export function disconnect() {
  userClosed = true
  if (retryTimer) clearTimeout(retryTimer)
  stopHeartbeat()
  if (ws) ws.close()
  ws = null
  setStatus('closed')
}

export function getWsStatus(): WsStatus {
  return status
}

// P2-3：可入队的消息类型（指令类；流式增量/纯查询无重发价值）
// v3.36（2026-08-10 事故修复）：stop 入队——此前 stop 不在白名单，WS 半开/断线
// 瞬间点停止 send 失败直接丢弃（后端收不到 → 前端永不复位）。
// 2026-12 发送失败需求：chat 不入队——断线时该条消息标「发送失败」，由用户点「重发」手动补发，
// 避免界面显示失败、重连后台又自动替他发；delete_message 幂等，可入队重放。
const QUEUABLE_TYPES = new Set(['manual_fold', 'experience_reshape', 'set_budget', 'stop', 'permission_response', 'delete_message'])

/** 发送 JSON 消息到后端；连接未就绪返回 false（调用方提示）。
 *  P2-3：指令类消息在断线时入队待重发（重连后 flush），不再静默丢失。 */
export function send(payload: Record<string, unknown>): boolean {
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    const t = String(payload.type ?? '')
    if (QUEUABLE_TYPES.has(t) && pendingQueue.length < PENDING_MAX) {
      pendingQueue.push({ ...payload })
      console.warn(`[ws] 连接未就绪，消息已入待重发队列（${t}，队列 ${pendingQueue.length}）`)
    }
    return false
  }
  try {
    ws.send(JSON.stringify(payload))
    return true
  } catch (e) {
    const t = String(payload.type ?? '')
    if (QUEUABLE_TYPES.has(t) && pendingQueue.length < PENDING_MAX) {
      pendingQueue.push({ ...payload })
      console.warn(`[ws] 发送失败，消息已入待重发队列（${t}: ${e}）`)
    }
    return false
  }
}

                                          
function flushPending() {
  if (pendingQueue.length === 0 || !ws || ws.readyState !== WebSocket.OPEN) return
  const remaining: AnyPayload[] = []
  for (const payload of pendingQueue) {
    try {
      ws.send(JSON.stringify(payload))
    } catch {
      remaining.push(payload)                
    }
  }
  if (remaining.length < pendingQueue.length) {
    console.warn(`[ws] 重连补发 ${pendingQueue.length - remaining.length} 条积压消息`)
  }
  pendingQueue = remaining
}

                      
export function pendingQueueLength(): number {
  return pendingQueue.length
}

                          
export function clearPendingQueueForTest() {
  pendingQueue = []
}

                                
export function resetReplayForTest() {
  lastSeq = 0
  lastEpoch = 0
  replaying = false
  replayQueue = []
  replayQueueOverflowWarned = false
}

export function subscribeStatus(fn: StatusListener): () => void {
  statusListeners.add(fn)
  return () => statusListeners.delete(fn)
}

                                                     
                               
export function subscribeEvent(type: string, fn: EventListener, enabled: boolean): () => void {
  if (!type || !enabled) return () => undefined
  let set = eventListeners.get(type)
  if (!set) {
    set = new Set()
    eventListeners.set(type, set)
  }
  set.add(fn)
  return () => {
    set!.delete(fn)
    if (set!.size === 0) eventListeners.delete(type)
  }
}
