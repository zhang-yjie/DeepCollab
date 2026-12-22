                                    
                                    
                                        
import { createStore, useStore } from './createStore'
import { appendCardMessage } from './messages'
import type { RoleKey } from '../types'
import { ROLE_COLOR as ROLE_COLOR_SRC, ROLE_LABEL as ROLE_LABEL_SRC } from '../lib/roles'

export type SubtaskStatus = 'running' | 'success' | 'failed' | 'timeout' | 'error'

export interface SubtaskToolEventItem {
  toolCallId?: string
  name: string
  status: 'running' | 'done' | 'error'
  message?: string
  result?: { success?: boolean; message?: string }
}

export interface SubtaskItem {
  taskId: string
  title: string
  role: RoleKey
  model?: string
  status: SubtaskStatus
                                                                      
                                          
  convId: string
  resultSummary: string                                                   
  content: string                                            
  error: string                                        
  toolEvents: SubtaskToolEventItem[]              
  usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number }
  lastProgress?: SubtaskProgress
  currentTool?: string
  currentArgs?: string
  currentStartedAt?: number
  thinking?: string
  ts: number
  durationMs?: number                                                 
}

export interface SubtasksState {
  byId: Record<string, SubtaskItem>
  order: string[]                               
}

export interface SubtaskProgress {
  elapsed_s?: number
  iteration?: number
  last_tool?: string
  last_tool_status?: string
  current_tool?: string
  current_args?: string
  current_elapsed_s?: number
  budget_s?: number
  started_at?: number
  ts: number
}

export function formatDuration(sec?: number): string {
  if (sec == null || !Number.isFinite(sec) || sec < 0) return '—'
  const total = Math.floor(sec)
  if (total < 60) return `${total}s`
  const m = Math.floor(total / 60)
  if (m < 60) {
    const r = total % 60
    return r > 0 ? `${m}m${r}s` : `${m}m`
  }
  const h = Math.floor(m / 60)
  const r = m % 60
  return r > 0 ? `${h}h${r}m` : `${h}h`
}

export const subtasksStore = createStore<SubtasksState>({ byId: {}, order: [] })

function upsert(taskId: string, patch: Partial<SubtaskItem>) {
  const s = subtasksStore.get()
  const prev = s.byId[taskId]
  if (!prev) return
  const next = { ...prev, ...patch }
  const byId = { ...s.byId, [taskId]: next }
  subtasksStore.set({ byId })
}

                                                         
                                                                 
type _Delta = { content: string; thinking: string; reset: boolean }

let _deltaBuf = new Map<string, _Delta>()
let _deltaTimer: ReturnType<typeof setTimeout> | null = null

function _flushDeltaBuffer() {
  _deltaTimer = null
  if (_deltaBuf.size === 0) return
  const s = subtasksStore.get()
  const byId = { ...s.byId }
  let changed = false
  for (const [taskId, d] of _deltaBuf) {
    const prev = byId[taskId]
    if (!prev) continue
    if (prev.status !== 'running') continue
    const thinking = d.reset ? '' : (prev.thinking ?? '')
    byId[taskId] = {
      ...prev,
      content: d.content ? (prev.content + d.content).slice(-20000) : prev.content,
      thinking: d.thinking ? (thinking + d.thinking).slice(-20000) : thinking,
    }
    changed = true
  }
  _deltaBuf = new Map()
  if (changed) subtasksStore.set({ byId })
}

function _pushDelta(taskId: string, kind: 'content' | 'thinking', chunk: string, reset = false) {
  const item = subtasksStore.get().byId[taskId]
  if (!item || item.status !== 'running') return
  const prev = _deltaBuf.get(taskId) ?? { content: '', thinking: '', reset: false }
  if (reset && kind === 'thinking') prev.thinking = ''
  prev[kind] += chunk
  if (reset) prev.reset = true
  _deltaBuf.set(taskId, prev)
  if (_deltaTimer == null) _deltaTimer = setTimeout(_flushDeltaBuffer, 100)
}

function _pushToken(taskId: string, chunk: string) {
  _pushDelta(taskId, 'content', chunk)
}

                                                            

export function subtaskEventToStore(ev: {
  type: string
  task_id?: string
  title?: string
  role?: RoleKey
  model?: string
  content?: string
  name?: string
  status?: string
  tool_call_id?: string
  message?: string
  result?: { success?: boolean; message?: string }
  result_summary?: string
  error?: string
  usage?: SubtaskItem['usage']
  ts?: number
  elapsed_s?: number
  iteration?: number
  last_tool?: string
  last_tool_status?: string
  current_tool?: string
  current_args?: string
  current_elapsed_s?: number
  execution_timeout_s?: number
  started_at?: number
  arguments_summary?: string
  reset?: boolean
                                                                 
  conversation_id?: string
  conv_id?: string
                                                       
                                                      
  parent_conv_id?: string
  data?: Record<string, unknown>
}) {
  const s = subtasksStore.get()
  const taskId = ev.task_id ?? ''
  if (!taskId) return

  if (ev.type === 'subtask_start') {
    if (s.byId[taskId]) return                       
                                                        
                                                                      
                                 
    const convId = ev.parent_conv_id || ev.conversation_id || ev.conv_id || ''
    const item: SubtaskItem = {
      taskId,
      title: ev.title ?? '',
      role: ev.role ?? 'subtask',
      model: ev.model,
      status: 'running',
      convId,
      resultSummary: '',
      content: '',
      thinking: '',
      error: '',
      toolEvents: [],
      usage: ev.usage,
      ts: ev.ts ?? Date.now(),
    }
    subtasksStore.set({ byId: { ...s.byId, [taskId]: item }, order: [...s.order, taskId] })
                                                       
    if (convId) appendCardMessage(convId, 'subtask', taskId, `子任务启动：${ev.title ?? taskId}`)
    return
  }
  if (!s.byId[taskId]) return

  switch (ev.type) {
    case 'subtask_token':
      _pushToken(taskId, ev.content ?? '')
      break
    case 'subtask_reasoning':
      _pushDelta(taskId, 'thinking', ev.content ?? '', Boolean(ev.reset))
      break
    case 'subtask_progress':
      {
        const patch: Partial<SubtaskItem> = {
          lastProgress: {
            elapsed_s: ev.elapsed_s,
            iteration: ev.iteration,
            last_tool: ev.last_tool,
            last_tool_status: ev.last_tool_status,
            current_tool: ev.current_tool,
            current_args: ev.current_args,
            current_elapsed_s: ev.current_elapsed_s,
            budget_s: ev.execution_timeout_s,
            started_at: ev.started_at,
            ts: Date.now(),
          },
        }
        const hbTool = ev.current_tool ?? ''
        if (hbTool && hbTool !== s.byId[taskId].currentTool) {
          patch.currentTool = hbTool
          patch.currentArgs = ev.current_args ?? ''
          patch.currentStartedAt = Date.now() - Math.max(0, (ev.current_elapsed_s ?? 0) * 1000)
        }
        upsert(taskId, patch)
      }
      break
    case 'subtask_tool_event': {
                                                              
      const item: SubtaskToolEventItem = {
        toolCallId: ev.tool_call_id,
        name: ev.name ?? '',
        status: (ev.status as SubtaskToolEventItem['status']) ?? 'running',
        message: ev.message,
        result: ev.result,
      }
      const prev = s.byId[taskId].toolEvents
      const idx = item.toolCallId ? prev.findIndex((t) => t.toolCallId === item.toolCallId) : -1
      const toolEvents = idx >= 0 ? prev.map((t, i) => (i === idx ? { ...t, ...item } : t)) : [...prev, item]
      upsert(taskId, item.status === 'running'
        ? {
            toolEvents,
            currentTool: item.name,
            currentArgs: ev.arguments_summary ?? '',
            currentStartedAt: Date.now(),
          }
        : { toolEvents, currentTool: '', currentArgs: '', currentStartedAt: 0 })
      break
    }
    case 'subtask_done':
      upsert(taskId, {
        status: 'success',
        resultSummary: ev.result_summary ?? '',
        usage: ev.usage,
        // v3.91：成功即清错误——中间报错（命令/工具/流式）不影响最终成功展示
        error: '',
        currentTool: '',
        currentArgs: '',
        currentStartedAt: 0,
        durationMs: Math.max(0, Date.now() - (s.byId[taskId].ts || Date.now())),
      })
      break
    case 'subtask_resume':
      // v3.91：续跑（主模型批准延期后 resume）→ 回到运行中，终态事件到达后再定
      upsert(taskId, { status: 'running', error: '', currentTool: '', currentArgs: '', currentStartedAt: 0 })
      break
    case 'subtask_timeout':
      upsert(taskId, {
        status: 'timeout',
        error: ev.error ?? '子会话执行超时',
        currentTool: '',
        currentArgs: '',
        currentStartedAt: 0,
        durationMs: Math.max(0, Date.now() - (s.byId[taskId].ts || Date.now())),
      })
      break
    case 'subtask_error':
      upsert(taskId, {
        status: 'failed',
        error: ev.error ?? '子会话执行失败',
        currentTool: '',
        currentArgs: '',
        currentStartedAt: 0,
        durationMs: Math.max(0, Date.now() - (s.byId[taskId].ts || Date.now())),
      })
      break
    default:
      break
  }
}

   
                                           
                                 
                                                     
   
export function useSubtasks(convId?: string): SubtaskItem[] {
  return useStore(subtasksStore, (s) => {
    if (convId == null) return s.order.map((id) => s.byId[id])
    const out: SubtaskItem[] = []
    for (const id of s.order) {
      const st = s.byId[id]
      if (st && st.convId === convId) out.push(st)
    }
    return out
  })
}

                                                       
                                                    
export function useHasRunningSubtask(convId?: string): boolean {
  return useStore(subtasksStore, (s) => {
    if (convId == null) return s.order.some((id) => s.byId[id]?.status === 'running')
    return s.order.some((id) => s.byId[id]?.status === 'running' && s.byId[id]?.convId === convId)
  })
}

                                        
export const SUBTASK_STATUS_META: Record<SubtaskStatus, { label: string; cls: string }> = {
  running: { label: '运行中', cls: 'running' },
  success: { label: '成功', cls: 'success' },
  failed: { label: '失败', cls: 'failed' },
  timeout: { label: '超时', cls: 'timeout' },
  error: { label: '错误', cls: 'failed' },
}

                                                    
export const ROLE_COLOR: Record<RoleKey, string> = {
  ...ROLE_COLOR_SRC,
}

export const ROLE_LABEL: Record<RoleKey, string> = {
  ...ROLE_LABEL_SRC,
}
