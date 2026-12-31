                                       
                                                      
                                                                            
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useWs } from './hooks/useWs'
import { useWsEvent } from './hooks/useWsEvent'
import { connect, send } from './hooks/ws-manager'
import {
  applyRolePrefs,
  clearConversationContext,
  evolveRestart,
  evolveRestore,
  ensureBootstrapData,
  fetchEvolveVersions,
  fetchConversationMessageIndex,
  fetchConversations,
  isBootstrapDone,
  isApiError,
  readActiveConvId,
  useConversations,
  type ConversationDetail,
  type EvolveVersion,
  type TurnIndexItem,
} from './store/session'
import {
  applyConvDetailPlan,
  cachePlanListForConv,
  cacheRoleStateForConv,
  getCachedPlanListForConv,
  getCachedRoleStateForConv,
  isForeignConvEvent,
  pipelineEventToStore,
  pipelineStore,
  resetPipelineForConv,
  usePipelineConfirm,
  usePipelineRunning,
} from './store/pipeline'
import { costStore, costEventToStore, applyBudgetSet, startTurnBudgetBase } from './store/cost'
import { appendMessage, clearConversationMessages, convTurnCount, doneEventToStore, endThinkingSeg, finalizeStreamingForConfirm, firstLoadedId, getConvHasMore, isWindowAtTail, mergeAroundMessages, messagesStore, MSG_PAGE_SIZE, noticeEventToStore, panWindowNewer, panWindowOlder, pinWindowToTail, prependOlderMessages, restoreConversationMessages, rollbackBusyChat, setConvHasMore, startStreamingMessage, streamingEventToStore, switchConversation, toolEventToStore, toolProgressToStore, TURN_KEEP_LIMIT, useMessages, newLocalMsgId, numericMsgId } from './store/messages'
import { finalizeFailedTurn, markSendFailed, markStoppedTurn, removeFailedMessage } from './store/messages'
import type { ChatMessage } from './store/messages'
import { subtaskEventToStore, ROLE_COLOR, ROLE_LABEL, type SubtaskItem } from './store/subtasks'
import { AT_ROLES, resolveAtRole } from './lib/atRole'
import { setViewportAtBottom } from './store/messages'
import { AboveViewportHeightGuard, captureMessageAnchor, compensateToMessageAnchor } from './lib/scrollAnchor'
import { reviewEventToStore, reviewsStore } from './store/reviews'
import { testResultToStore, testsStore } from './store/tests'
import { collabEventToStore, fetchCollabStatus } from './store/collab'
import {
  conversationTitleToStore,
  isConversationRunning,
  permissionEventToStore,
  recoveredEventToStore,
  sceneUpdatedToStore,
  sessionStore,
  setRunningConvId,
  useActiveConvId,
  useActiveProjectId,
  useConversationsLoading,
  usePermission,
  dismissPermission,
  useRoleNames,
  useSettingsOpen,
  toggleSidebarCollapsed,
} from './store/session'
import { TitleBar } from './components/TitleBar'
import { Sidebar } from './components/Sidebar'
import { FlowPanel } from './components/FlowPanel'
import { EvolveCard } from './components/EvolveCard'
import { PermissionModal } from './components/PermissionModal'
import { SubtaskDrawer } from './components/SubtaskCard'
import { SettingsPanel } from './components/SettingsPanel'
import { MessageGroup } from './components/MessageGroup'
import { groupMessages } from './lib/groupMessages'
import { lastRenderedMessage } from './lib/msgActivity'
import { DialogHost } from './components/DialogHost'
import { Lightbox } from './components/Lightbox'
import { openLightbox } from './store/lightbox'
import { resolveImageSrc } from './lib/imgSrc'
import { useActivityCount } from './store/activity'
import { confirmDialog, toast } from './store/dialog'
import { apiFetch } from './api'
import { WS_URL } from './backend-url'
import {
  resetSideChatConv,
  sideChatEventToStore,
} from './store/sidechat'
import type { RoleKey, WsEvent } from './types'
import type { ElectronAPI, ShotShortcutInfo } from './electron'

const STEER_LIVE_EVENTS = new Set([
  'start', 'token', 'reasoning', 'reasoning_start', 'reasoning_end', 'role_switch',
  'assistant_message', 'pipeline_progress', 'plan_confirm_request', 'tool_event',
])

const STEER_SETTLE_EVENTS = new Set(['done', 'pipeline_abort'])

const STEER_STALL_MS = 60000

type SkillMenuEntry = { id: string; name: string; trigger: string }

const EXPERIENCE_UI_ENABLED = false

const NOTIFY_DEDUPE_MS = 2000
let lastNotifyConv = ''
let lastNotifyAt = 0

const ABORT_REASON_TEXT: Record<string, string> = {
  user: '已手动中止',
  internal_error: '内部错误',
  tool_protocol: '工具调用协议异常',
  llm_error: '模型调用失败',
  disconnect: '连接断开',
}

function tidyNotifyText(s: unknown, max = 120): string {
  const t = String(s ?? '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/[#>*`|]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  return t.length > max ? `${t.slice(0, max)}…` : t
}

let taskBadgeCount = 0

function drawTaskBadge(count: number): string {
  const size = 32
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')
  if (!ctx) return ''
  ctx.beginPath()
  ctx.arc(size / 2, size / 2, size / 2 - 1, 0, Math.PI * 2)
  ctx.fillStyle = '#e5484d'
  ctx.fill()
  const label = count > 99 ? '99+' : String(count)
  ctx.font = `bold ${label.length >= 3 ? 11 : label.length === 2 ? 15 : 18}px "Segoe UI", Arial, sans-serif`
  ctx.fillStyle = '#ffffff'
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillText(label, size / 2, size / 2 + 1)
  return canvas.toDataURL('image/png')
}

function bumpTaskBadge() {
  const api = window.electronAPI
  if (!api?.setTaskBadge) return
  taskBadgeCount += 1
  void api.setTaskBadge({ count: taskBadgeCount, icon: drawTaskBadge(taskBadgeCount) })
}

function sendTurnNotify(payload: { title: string; body: string; convId?: string }) {
  const api = window.electronAPI
  if (!api?.notifyTurnEnd) return
  void api.notifyTurnEnd(payload).then((shown) => {
    if (shown) bumpTaskBadge()
  })
}

function notifyTurnEnd(kind: 'done' | 'abort' | 'error', convId?: string, detail?: string, abortReason?: string) {
  const api = window.electronAPI
  if (!api?.notifyTurnEnd) return
  if (!sessionStore.get().notifyTurnEnd) return
  const key = convId ?? ''
  const now = Date.now()
  if (key === lastNotifyConv && now - lastNotifyAt < NOTIFY_DEDUPE_MS) return
  lastNotifyConv = key
  lastNotifyAt = now
  const conv = sessionStore.get().conversations.find((c) => c.id === convId)
  const convName = String(conv?.title ?? '').trim()
  const title = convName || 'Collab'
  if (kind === 'done') {
    const summary = tidyNotifyText(detail)
    sendTurnNotify({ title, body: summary || '本轮任务已完成', convId })
    return
  }
  if (kind === 'abort') {
    const isUser = abortReason === 'user'
    const reason = ABORT_REASON_TEXT[abortReason ?? ''] || abortReason || '未知原因'
    sendTurnNotify({ title, body: isUser ? reason : `中断原因：${reason}`, convId })
    return
  }
  const msg = tidyNotifyText(detail)
  sendTurnNotify({ title, body: msg || '任务执行出错', convId })
}

                                                     
// MSG_PAGE_SIZE（=10，消息区页大小）由 store/messages 统一导出：窗口保留上限 = 一页大小
export default function App() {
  const { status } = useWs()
  const [input, setInput] = useState('')
  const inputRef = useRef('')
  inputRef.current = input
                                                           
  const [atOpen, setAtOpen] = useState(false)
  const [atQuery, setAtQuery] = useState('')
  const atAnchorRef = useRef(0)
  const atCursorRef = useRef(0)
                                                 
  const [slashOpen, setSlashOpen] = useState(false)
  const [slashQuery, setSlashQuery] = useState('')
  const [slashActive, setSlashActive] = useState(0)
  const [slashSkills, setSlashSkills] = useState<SkillMenuEntry[] | null>(null)
  const slashCursorRef = useRef(0)
  const [atActive, setAtActive] = useState(0)
  const roleNames = useRoleNames()
  const atFiltered = useMemo(() => {
    const q = atQuery.trim().toLowerCase()
    if (!q) return AT_ROLES
    return AT_ROLES.filter((r) => (roleNames[r] ?? ROLE_LABEL[r]).toLowerCase().startsWith(q) || r.startsWith(q))
  }, [atQuery, roleNames])
  const slashFiltered = useMemo(() => {
    const list = slashSkills ?? []
    const q = slashQuery.trim().toLowerCase()
    if (!q) return list
    return list.filter((s) => s.name.toLowerCase().includes(q) || s.trigger.toLowerCase().includes(q))
  }, [slashQuery, slashSkills])
  const loadSlashSkills = async () => {
    try {
      const r = await apiFetch('/api/skills')
      if (!r.ok) {
        setSlashSkills([])
        return
      }
      const j = await r.json()
      const list = Array.isArray(j?.skills) ? j.skills : []
      setSlashSkills(
        list
          .filter((s: { disabled?: boolean; triggers?: string[] }) => !s.disabled && (s.triggers?.length ?? 0) > 0)
          .map((s: { id: string; name: string; triggers: string[] }) => ({ id: s.id, name: s.name, trigger: String(s.triggers[0]) })),
      )
    } catch {
      setSlashSkills([])
    }
  }
  const [drawerTask, setDrawerTask] = useState<SubtaskItem | null>(null)
                                                                   
  const [pendingImages, setPendingImages] = useState<string[]>([])
                                                                                    
  const [pendingFiles, setPendingFiles] = useState<{ name: string; path: string }[]>([])
  const fileInputRef = useRef<HTMLInputElement>(null)

                                                           
                                                      
  useEffect(() => {
    connect(WS_URL)
  }, [])
  useEffect(() => {
    const api = window.electronAPI
    if (!api?.onTaskBadgeReset) return
    return api.onTaskBadgeReset(() => {
      taskBadgeCount = 0
    })
  }, [])
  useEffect(() => {
    const api = window.electronAPI
    if (!api?.onOpenConversation) return
    return api.onOpenConversation((convId) => {
      if (!convId) return
      const exists = () => sessionStore.get().conversations.some((c) => c.id === convId)
      if (exists()) {
        switchConvRef.current(convId)
        return
      }
      void fetchConversations().then(() => {
        if (exists()) switchConvRef.current(convId)
      })
    })
  }, [])
  // 视口上方消息块高度变化监测（图片/Markdown/折叠等异步高度变化的滚动补偿）
  useEffect(() => {
    const el = chatRef.current
    if (!el) return
    const guard = new AboveViewportHeightGuard()
    guard.attach(el)
    guard.setFollowSource(() => atBottomRef.current)
    heightGuardRef.current = guard
    return () => {
      guard.destroy()
      heightGuardRef.current = null
    }
  }, [])
  // onEvent 是 useCallback([], ...) 闭包，读 ref 拿最新活动会话 id 做事件归属过滤
  const activeConvIdRef = useRef<string | null>(null)
  const newerStallRef = useRef<Map<string, number>>(new Map())
  // v3.74：启动引导数据统一走 ensureBootstrapData（config+项目+会话，带退避重试与去重）
  useEffect(() => {
    void ensureBootstrapData()
  }, [])
  const onEvent = useCallback((ev: WsEvent) => {
    const evConvId = (ev as { conversation_id?: string }).conversation_id
    steerEventTypeRef.current = ev.type
    if (STEER_LIVE_EVENTS.has(ev.type)) markSteerStartedRef.current(evConvId)
    // 全局单值 UI 状态（pipelineStore/costStore）只由当前活动会话的事件更新；
    // per-conv 动作（消息落库/流结束/runningConvIds）不受此限制照常执行。
    const foreign = isForeignConvEvent(evConvId, activeConvIdRef.current)
    switch (ev.type) {
      case 'mode_decided':
      case 'pipeline_progress':
      case 'plan_confirmed':
        if (foreign) break
        pipelineEventToStore(ev)
        break
      case 'collaborators_changed':
        cacheRoleStateForConv(evConvId, {
          activeRole: (ev as { active_role?: RoleKey | null }).active_role ?? null,
          roleLocked: (ev as { role_locked?: boolean }).role_locked ?? false,
          collaborators: (ev as { collaborators?: RoleKey[] }).collaborators ?? [],
        })
        if (foreign) break
        pipelineEventToStore(ev)
        break
      case 'plan_emitted':
        if (foreign) {
          // 非活动会话的计划只进 per-conv 缓存（切回该会话时恢复面板），不写全局
          cachePlanListForConv(evConvId, (ev as { plan_list?: import('./types').PlanStep[] }).plan_list ?? [])
          break
        }
        pipelineEventToStore(ev)
        break
      case 'plan_confirm_request':
        if (foreign) {
          cachePlanListForConv(evConvId, (ev as { plan_list?: import('./types').PlanStep[] }).plan_list ?? [])
          noticeEventToStore(ev)
          setRunningConvId(evConvId ?? '', false)
          flushPendingSteersRef.current(evConvId)
          break
        }
        pipelineEventToStore(ev)
        noticeEventToStore(ev)
        finalizeStreamingForConfirm(ev.conversation_id ?? '')
        pipelineStore.set({ running: false })
        setRunningConvId(ev.conversation_id ?? '', false)
        flushPendingSteersRef.current(ev.conversation_id)
        break
      case 'assistant_message':
        noticeEventToStore(ev)
        if (!(ev as { speaker?: string }).speaker) {
          finalizeStreamingForConfirm(ev.conversation_id ?? '')
          if (!foreign) pipelineStore.set({ running: false })
          setRunningConvId(ev.conversation_id ?? '', false)
          flushPendingSteersRef.current(ev.conversation_id)
        }
        break
      case 'token':
      case 'reasoning':
        streamingEventToStore(ev)
        break
      case 'reasoning_start':
        startStreamingMessage(ev.conversation_id ?? '', ev as { seg_id?: string; role?: string })
        break
      case 'role_switch':
        startStreamingMessage(ev.conversation_id ?? '', ev as { seg_id?: string; role?: string })
        break
      case 'reasoning_end':
                                        
        endThinkingSeg(ev.conversation_id ?? '', (ev as { seg_id?: string }).seg_id)
        break
      case 'done':
        newerStallRef.current.delete(ev.conversation_id ?? '')
        notifyTurnEnd('done', ev.conversation_id, ev.content)
        if (foreign) {
          // 非活动会话收尾：消息落库 + 运行标记，不动全局 running/cost
          doneEventToStore(ev)
          setRunningConvId(ev.conversation_id ?? '', false)
          flushPendingSteersRef.current(ev.conversation_id)
          break
        }
        costEventToStore(ev)
        doneEventToStore(ev)
                                                     
                                                
        pipelineStore.set({ confirm: null, running: false })
        setRunningConvId(ev.conversation_id ?? '', false)
        setStopping(false)               
                                                  
        flushPendingSteersRef.current(ev.conversation_id)
        break
      case 'error':
        noticeEventToStore(ev)
        if (!(ev.content ?? '').includes('会话有进行中任务')) notifyTurnEnd('error', ev.conversation_id, ev.content)
        {
          const busyLock = (ev.content ?? '').includes('会话有进行中任务')
          if (busyLock) {
            const convId = ev.conversation_id ?? ''
            const restored = rollbackBusyChat(convId)
            if (steerRequeueOnBusyRef.current(convId)) {
              toast('会话忙，待发消息已重新排队，稍后自动重试', 'error')
            } else if (restored.length > 0) {
              toast('会话忙，消息未送达，已放回输入框', 'error')
              if (!inputRef.current.trim()) setInput(restored[restored.length - 1])
            }
          } else {
            finalizeFailedTurn(ev.conversation_id ?? '')
          }
        }
        break
      case 'busy':
      case 'explore_unsupported':
      case 'test_list_emitted':
      case 'manual_fold_result':
      case 'experience_reshape_result':
      case 'cost_warning': // C18 验收闭环（§12 J3）：预算告警前端渲染（cost_warning 事件）
      case 'cost_notice': // C18 验收修复：预算 60% 提示（此前 messages.ts 有处理但未接线，死代码）
      case 'advice':      // C18 验收修复：高风险任务建议（LLM 主动/系统兜底）
        noticeEventToStore(ev)
                                                   
        if (ev.type === 'manual_fold_result') setFolding(false)
        if (ev.type === 'experience_reshape_result') setReshaping(false)
        break
                       
      case 'subtask_start':
      case 'subtask_token':
      case 'subtask_reasoning':
      case 'subtask_progress':
      case 'subtask_tool_event':
      case 'subtask_done':
      case 'subtask_error':
      case 'subtask_timeout':
        subtaskEventToStore(ev)
        break
      case 'anchor_request_review_start':
      case 'review_verdict':
        reviewEventToStore(ev)
        break
      case 'test_result':
        testResultToStore(ev)
        break
      case 'skill_state_emitted':
        collabEventToStore(ev)
        break
                            
      case 'pipeline_abort':
        newerStallRef.current.delete(ev.conversation_id ?? '')
        notifyTurnEnd('abort', ev.conversation_id, undefined, ev.abort_reason)
        if (ev.abort_reason === 'user') markStoppedTurn(ev.conversation_id ?? '')
        finalizeStreamingForConfirm(ev.conversation_id ?? '')
        if (!foreign) {
          pipelineStore.set({ running: false })
          setStopping(false)
        }
        setRunningConvId(ev.conversation_id ?? '', false)
        flushPendingSteersRef.current(ev.conversation_id)
        break
      case 'permission_prompt':
        permissionEventToStore(ev)
        break
      case 'pipeline_recovered':
        recoveredEventToStore(ev)
        break
      case 'auto_resume': {
        const note = ev.retry_no && ev.limit
          ? `检测到上一轮执行中断（${ev.abort_reason || '未知原因'}），系统已自动续跑 ${ev.retry_no}/${ev.limit}`
          : '检测到上一轮执行中断，系统已自动续跑'
        noticeEventToStore({ type: 'busy', message: note, conversation_id: ev.conversation_id })
        setRunningConvId(evConvId ?? '', true)
        if (!foreign) {
          pipelineStore.set({ running: true })
          setStopping(false)
        }
        break
      }
      case 'scene_updated':
                                           
        sceneUpdatedToStore(ev)
        break
      case 'conversation_title':
                                                 
        conversationTitleToStore(ev)
        break
                                      
      case 'start':
        newerStallRef.current.delete(ev.conversation_id ?? '')
        setRunningConvId(ev.conversation_id ?? '', true)
        if (foreign) break
        startTurnBudgetBase()
        pipelineStore.set({ running: true })
        break
      case 'tool_event':
                                                  
        toolEventToStore(ev)
        break
      case 'tool_progress':
        toolProgressToStore(ev)
        break
      case 'clarify_question':
        if (ev.options && ev.options.length > 0) {
          noticeEventToStore({ type: 'busy', message: `需要澄清：${ev.options.join(' / ')}`, conversation_id: ev.conversation_id })
        }
        break
      case 'compress_done':
        noticeEventToStore({ type: 'busy', message: '上下文已自动压缩', conversation_id: ev.conversation_id })
        break
      case 'degenerate_retry':
        noticeEventToStore({
          type: 'busy',
          message: `检测到模型输出异常（内容重复退化），已中断并重新生成 ${
            ev.attempt ?? 1
          }/${ev.max_attempts ?? 2}`,
          conversation_id: ev.conversation_id,
        })
        break
      case 'steer_consumed':
                                     
                                                         
        if (ev.content) {
          const evId = (ev as { id?: string }).id
          setPendingSteersSync((prev) =>
            evId
              ? prev.filter((s) => s.id !== evId)
              : prev.filter((s) => s.content !== ev.content)
          )
        }
        break
      case 'steer_requeue':
                                                 
        handleSteerRequeue(ev as { conversation_id?: string; content?: string; id?: string })
        break
      case 'side_chat_done':
      case 'side_chat_error':
      case 'side_chat_delta':
        sideChatEventToStore(ev)
        break
      case 'budget_set':
        applyBudgetSet(ev)
        break
                                           
      case 'evolve_code_plan':
                                   
        setEvolvePlan({ plan: ev.plan, convId: ev.conversation_id })
        break
      case 'evolve_apply_progress':
        setEvolveProgress({ stage: ev.stage, message: ev.message, detail: ev.detail })
        break
      case 'evolve_ready_restart':
        setEvolveProgress({ stage: 'ready_restart', message: '全部测试通过，等待重启确认' })
        setEvolveRestartReady(true)
        setIsEvolveRestarting(true)
        break
      case 'evolve_error':
        setEvolveProgress({ stage: 'error', message: ev.error })
        setEvolveRestartReady(false)
        setIsEvolveRestarting(false)
        break
      default:
        break
    }
    steerEventTypeRef.current = ''
  }, [])

                                            
  useWsEvent('mode_decided', onEvent, status === 'open')
  useWsEvent('pipeline_progress', onEvent, status === 'open')
  useWsEvent('plan_emitted', onEvent, status === 'open')
  useWsEvent('plan_confirm_request', onEvent, status === 'open')
                                                                      
                                                                  
                                                 
  useWsEvent('assistant_message', onEvent, status === 'open')
  useWsEvent('plan_confirmed', onEvent, status === 'open')
  useWsEvent('collaborators_changed', onEvent, status === 'open')
  useWsEvent('subtask_start', onEvent, status === 'open')
  useWsEvent('subtask_token', onEvent, status === 'open')
  useWsEvent('subtask_reasoning', onEvent, status === 'open')
  useWsEvent('subtask_progress', onEvent, status === 'open')
  useWsEvent('subtask_tool_event', onEvent, status === 'open')
  useWsEvent('subtask_done', onEvent, status === 'open')
  useWsEvent('subtask_error', onEvent, status === 'open')
  useWsEvent('subtask_timeout', onEvent, status === 'open')
  useWsEvent('anchor_request_review_start', onEvent, status === 'open')
  useWsEvent('review_verdict', onEvent, status === 'open')
  useWsEvent('test_result', onEvent, status === 'open')
  useWsEvent('tool_progress', onEvent, status === 'open')
  useWsEvent('skill_state_emitted', onEvent, status === 'open')
  useWsEvent('test_list_emitted', onEvent, status === 'open')
  useWsEvent('manual_fold_result', onEvent, status === 'open')
  useWsEvent('experience_reshape_result', onEvent, status === 'open')
  useWsEvent('error', onEvent, status === 'open')
  useWsEvent('pipeline_abort', onEvent, status === 'open')
  useWsEvent('permission_prompt', onEvent, status === 'open')
  useWsEvent('token', onEvent, status === 'open')
  useWsEvent('reasoning', onEvent, status === 'open')
  useWsEvent('reasoning_start', onEvent, status === 'open')
  useWsEvent('role_switch', onEvent, status === 'open')
                                              
  useWsEvent('reasoning_end', onEvent, status === 'open')
  useWsEvent('busy', onEvent, status === 'open')
  useWsEvent('explore_unsupported', onEvent, status === 'open')
  useWsEvent('pipeline_recovered', onEvent, status === 'open')
  useWsEvent('auto_resume', onEvent, status === 'open')
  useWsEvent('scene_updated', onEvent, status === 'open') // 场景切换（验收定稿）
  useWsEvent('conversation_title', onEvent, status === 'open') // v3.54：自动命名同步侧栏
useWsEvent('steer_consumed', onEvent, status === 'open') // v3.26：补注册（此前仅 onEvent 有 case，未订阅导致待定引导条目无法按事件移除）
  useWsEvent('steer_requeue', onEvent, status === 'open') // v3.50：空闲引导回推（前端转 chat 续轮）
  useWsEvent('side_chat_done', onEvent, status === 'open') // 侧边咨询回包（只读，不落主会话）
  useWsEvent('side_chat_error', onEvent, status === 'open')
  useWsEvent('side_chat_delta', onEvent, status === 'open') // 侧边咨询增量（思考/正文流式，不落库）
                         
  useWsEvent('start', onEvent, status === 'open')
  useWsEvent('tool_event', onEvent, status === 'open')
  useWsEvent('clarify_question', onEvent, status === 'open')
  useWsEvent('compress_done', onEvent, status === 'open')
  useWsEvent('degenerate_retry', onEvent, status === 'open')
  useWsEvent('budget_set', onEvent, status === 'open')
  useWsEvent('cost_warning', onEvent, status === 'open') // C18 验收闭环（§12 J3）
  useWsEvent('cost_notice', onEvent, status === 'open') // C18 验收修复（此前未订阅）
  useWsEvent('advice', onEvent, status === 'open')      // C18 验收修复（此前未订阅）
  useWsEvent('done', onEvent, status === 'open')
                   
  useWsEvent('evolve_code_plan', onEvent, status === 'open')
  useWsEvent('evolve_apply_progress', onEvent, status === 'open')
  useWsEvent('evolve_ready_restart', onEvent, status === 'open')
  useWsEvent('evolve_error', onEvent, status === 'open')

              
  const activeConvId = useActiveConvId()
  activeConvIdRef.current = activeConvId
  useEffect(() => {
    resetSideChatConv(activeConvId || '')
  }, [activeConvId])
  const conversations = useConversations()
  const conversationsLoading = useConversationsLoading()
                          
  const messages = useMessages(activeConvId || undefined)
                                                        
  // v3.xx：聊天输入框草稿按会话独立保存（文本 + 图片 + 附件），切换会话时恢复
  const convDraftsRef = useRef<Record<string, { text: string; images: string[]; files: { name: string; path: string }[] }>>({})
  const prevConvRef = useRef(activeConvId)
  useEffect(() => {
    const prev = prevConvRef.current
    if (prev && prev !== activeConvId) {
      convDraftsRef.current[prev] = { text: input, images: pendingImages, files: pendingFiles }
    }
    prevConvRef.current = activeConvId
    const d = activeConvId ? convDraftsRef.current[activeConvId] : undefined
    setInput(d?.text ?? '')
    setPendingImages(d?.images ?? [])
    setPendingFiles(d?.files ?? [])
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeConvId])
  const permission = usePermission()
  const settingsOpen = useSettingsOpen()

             
  const activeProjectId = useActiveProjectId()

                                            
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b') {
        e.preventDefault()
        toggleSidebarCollapsed()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

                                                        
                                
                                                     
  const onInputChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const v = e.target.value
    const cur = e.target.selectionStart ?? v.length
    setInput(v)
    if (!v) {
      setAtOpen(false)
      setSlashOpen(false)
      return
    }
    if (cur >= 1 && (v[0] === '/' || v[0] === '／') && !/\s/.test(v.slice(1, cur))) {
      setSlashQuery(v.slice(1, cur))
      setSlashOpen(true)
      setSlashActive(0)
      setAtOpen(false)
      slashCursorRef.current = cur
      if (!slashOpen) void loadSlashSkills()
      return
    }
    setSlashOpen(false)
    const idx = v.lastIndexOf('@', cur - 1)
    if (idx >= 0 && !/\s/.test(v.slice(idx + 1, cur))) {
      atAnchorRef.current = idx
      atCursorRef.current = cur
      setAtQuery(v.slice(idx + 1, cur))
      setAtOpen(true)
      setAtActive(0)                      
    } else {
      setAtOpen(false)
    }
  }
                                        
  const pickAtRole = (r: RoleKey) => {
    const label = roleNames[r] ?? ROLE_LABEL[r]
    const v = input
    const anchor = Math.min(atAnchorRef.current, v.length)
    const cursor = Math.min(atCursorRef.current, v.length)
    const nv = v.slice(0, anchor) + '@' + label + ' ' + v.slice(cursor)
    setInput(nv)
    setAtOpen(false)
    const pos = anchor + 1 + label.length + 1
    requestAnimationFrame(() => {
      const ta = taRef.current
      if (ta) {
        ta.focus()
        ta.setSelectionRange(pos, pos)
      }
    })
  }

  const pickSlashSkill = (s: SkillMenuEntry) => {
    const v = input
    const cur = Math.min(slashCursorRef.current, v.length)
    const rest = v.slice(cur).replace(/^\s+/, '')
    const nv = s.trigger + ' ' + rest
    setInput(nv)
    setSlashOpen(false)
    const pos = s.trigger.length + 1
    requestAnimationFrame(() => {
      const ta = taRef.current
      if (ta) {
        ta.focus()
        ta.setSelectionRange(pos, pos)
      }
    })
  }

  const sendChatContent = (content: string, opts?: { convId?: string; images?: string[]; files?: { path: string }[]; sendContent?: string; role?: RoleKey | null }) => {
                                                         
    const convId = opts?.convId || activeConvId
    const sendText = (opts?.sendContent ?? content).trim()
    if (!convId || !sendText) return
    const clientMsgId = newLocalMsgId('u')
                                                        
    appendMessage(convId, {
      id: clientMsgId,
      clientId: clientMsgId,
      role: 'user',
      content: content.trim(),
      sentText: sendText,
      ts: Date.now(),
      optimistic: true,
      images: opts?.images,
      attachments: opts?.files?.map((f) => ({ name: f.path.split(/[\\/]/).pop() || f.path, path: f.path })),
    })
                                               
                                                                  
                                               
                                                             
                                                   
    // v3.9x：占位携带角色提示（@角色 或当前锁定角色）——思考中即显示正确角色，
    // 不依赖 reasoning_start 到达后再校准（首次首帧前不再闪现「大哥」）
    const assistantMsgId = startStreamingMessage(convId, opts?.role ? { role: opts.role } : undefined)
                                                     
                      
                                                   
    const activeRole = pipelineStore.get().activeRole ?? 'main'
    const effort = sessionStore.get().roleEfforts[activeRole] ?? 'none'
    const sent = send({
      type: 'chat',
      content: sendText,
      conversation_id: convId,
      client_msg_id: clientMsgId,
      assistant_msg_id: assistantMsgId,
      images: opts?.images && opts.images.length > 0 ? opts.images : undefined,
      files: opts?.files && opts.files.length > 0 ? opts.files.map((f) => f.path) : undefined,
      reasoning_effort: effort,
      project_id: activeProjectId || undefined,
    })
    if (sent === false) markSendFailed(convId, clientMsgId)
  }
  const submit = (content: string) => {
    if (!content.trim()) return
                                                 
                                   
    const trimmed = content.trim()
    const { role: atRole, rest: atRest } = resolveAtRole(trimmed, roleNames)
                                                            
                                                         
                             
    if (status !== 'open') {
      toast('连接已断开，消息未发送，可在失败的消息上点「重发」', 'error')
    }
                                                
    if (!activeConvId) {
      toast('请先在左侧新建或选择会话', 'error')
      return
    }
                                               
                                                   
                                        
                                               
                                 
                                                     
                                                           
    if (running || isConversationRunning(activeConvId)) {
      const steerConvId = activeConvId
      // v3.99：运行中输入 = 仅入待发队列，默认不打断当前轮（防手误敲字中断模型）；
      // 本轮全部回复结束后自动作为新对话发送。需要立刻生效时由用户点击待发条目
      //（sendSteerNow）显式触发 stop + 立即发送。
      pinChatOnSend()
      setPendingSteersSync((prev) => [
        ...prev,
        {
          id: `q-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
          convId: steerConvId,
          content: atRole ? (atRest.trim() || trimmed) : trimmed,
          sendContent: trimmed,
          role: atRole ?? pipelineStore.get().activeRole,
          status: 'pending' as const,
          kind: 'queued' as const,
          images: pendingImages.length > 0 ? pendingImages : undefined,
          files: pendingFiles.length > 0 ? pendingFiles : undefined,
        },
      ])
      setInput('')
      setPendingImages([])
      setPendingFiles([])
      return
    }
    setAtOpen(false)
    setSlashOpen(false)
    pinChatOnSend()
    sendChatContent(atRest, {
      images: pendingImages,
      files: pendingFiles,
      sendContent: trimmed,
      role: atRole ?? pipelineStore.get().activeRole,
    })
    setInput('')
    setPendingImages([])
    setPendingFiles([])
  }
  const onSend = () => submit(input)
  type SteerItem = {
    id: string
    convId: string
    content: string
    status: 'pending' | 'sent'
    kind?: 'steer' | 'queued'
    images?: string[]
    files?: { name: string; path: string }[]
    role?: RoleKey | null
    sendContent?: string
  }
  const [pendingSteers, setPendingSteers] = useState<SteerItem[]>([])
                                                         
                                                  
                                             
                                                              
  const pendingSteersRef = useRef(pendingSteers)
  const setPendingSteersSync = (updater: (prev: SteerItem[]) => SteerItem[]) => {
    pendingSteersRef.current = updater(pendingSteersRef.current)
    setPendingSteers(pendingSteersRef.current)
  }
                                                                 
                                                        
                                                                    
                                                      
                                                                        
                                         
                                            
                                 
                                                           
                                                 
                                                      
  const flushPendingSteers = (convId?: string) => {
    const target = convId || activeConvId
    if (!target) return
    const settle = STEER_SETTLE_EVENTS.has(steerEventTypeRef.current)
    const flight = steerFlightRef.current[target]
    if (flight) {
      if (settle && flight.started) {
        delete steerFlightRef.current[target]
      } else if (Date.now() - flight.at <= STEER_STALL_MS) {
        window.setTimeout(() => flushPendingSteersRef.current(target), 1000)
        return
      } else {
        delete steerFlightRef.current[target]
      }
    }
    const items = pendingSteersRef.current.filter((s) => s.convId === target && s.status !== 'sent')
    if (items.length === 0) return
    const pipeline = pipelineStore.get()
    if ((pipeline.running && !pipeline.confirm) || isConversationRunning(target)) {
      window.setTimeout(() => flushPendingSteersRef.current(target), 1000)
      return
    }
    const [next] = items
    setPendingSteersSync((prev) => prev.filter((s) => s.id !== next.id))
    steerFlightRef.current[target] = { at: Date.now(), started: false, item: next }
    sendChatContent(next.content, {
      convId: next.convId,
      images: next.images,
      files: next.files,
      role: next.role,
      sendContent: next.sendContent,
    })
  }
  const flushPendingSteersRef = useRef(flushPendingSteers)
  flushPendingSteersRef.current = flushPendingSteers
  const steerFlightRef = useRef<Record<string, { at: number; started: boolean; item: SteerItem }>>({})
  const steerEventTypeRef = useRef('')
  const markSteerStarted = (convId?: string) => {
    const flight = convId ? steerFlightRef.current[convId] : undefined
    if (flight && !flight.started) flight.started = true
  }
  const markSteerStartedRef = useRef(markSteerStarted)
  markSteerStartedRef.current = markSteerStarted
  const steerRequeueOnBusy = (convId: string): boolean => {
    const flight = steerFlightRef.current[convId]
    if (!flight) return false
    delete steerFlightRef.current[convId]
    setPendingSteersSync((prev) => [{ ...flight.item, status: 'pending' as const }, ...prev])
    window.setTimeout(() => flushPendingSteersRef.current(convId), 10000)
    return true
  }
  const steerRequeueOnBusyRef = useRef(steerRequeueOnBusy)
  steerRequeueOnBusyRef.current = steerRequeueOnBusy
                                                         
                                                  
                                         
                                                    
  const handleSteerRequeue = (ev: { conversation_id?: string; content?: string; id?: string }) => {
    const convId = ev.conversation_id || activeConvId
    if (!convId || !ev.content) return
    // v3.77：空闲引导回推直接作为新对话发送（不再依赖待定列表）
    setPendingSteersSync((prev) => prev.filter((x) => x.id !== ev.id && x.content !== ev.content))
    sendChatContent(ev.content, { convId })
  }
  const sendSteerNow = (s: SteerItem) => {
    const convId = s.convId || activeConvId
    if (!convId) return
    if (s.status === 'sent') return
    setPendingSteersSync((prev) => prev.filter((x) => x.id !== s.id))
    const opts = {
      convId,
      images: s.images,
      files: s.files,
      role: s.role,
      sendContent: s.sendContent,
    }
    if (!running && !isConversationRunning(convId)) {
      sendChatContent(s.content, opts)
      return
    }
    // v3.77/v3.99：运行中点击待发条目 = 强制结束当前轮 + 该消息作为新对话立即发送
    send({ type: 'stop', conversation_id: convId })
    sendChatContent(s.content, opts)
  }
  const removeSteer = (s: SteerItem) => {
    setPendingSteersSync((prev) => prev.filter((x) => x.id !== s.id))
  }
  const switchConv = (convId: string) => {
    const prevConv = activeConvId
    if (prevConv && prevConv !== convId) cachePlanListForConv(prevConv, pipelineStore.get().planList)
    // 项目高亮跟随当前会话：切换会话时把 activeProjectId 同步为该会话所属项目，
    // 修复「高亮停留在最后一次创建/点击的项目」——此前仅点项目行才会更新 activeProjectId
    const targetConv = sessionStore.get().conversations.find((c) => c.id === convId)
    sessionStore.set({
      activeConvId: convId,
      ...(targetConv?.projectId ? { activeProjectId: targetConv.projectId } : {}),
    })
    switchConversation(convId)
    if (convId && !targetConv) void fetchConversations()
    // 需求确认：切换会话后视图应处于最底部（消息渲染完成后在 layout effect 中执行）
    setViewportAtBottom(convId, true)
    pinWindowToTail(convId)
    atBottomRef.current = true
    // 窗口曾向上滑动（最新侧被卸载）→ 先补回最新一页，确保「切换会话后处于最底部」
    void applyRolePrefs(convId)
    reviewsStore.set({ byTarget: {}, order: [] })
    testsStore.set({ rows: [] })
    // 计划面板与运行态跟随目标会话真实状态：planList 取 per-conv 缓存（无缓存异步
    // 补拉 detail），running 取 runningConvIds（旧会话可能仍在后台运行）
    const cachedPlan = getCachedPlanListForConv(convId)
    const cachedRole = getCachedRoleStateForConv(convId)
    pipelineStore.set({ mode: null, confirm: null, planList: cachedPlan ?? [], needSplit: false, running: isConversationRunning(convId), activeRole: cachedRole?.activeRole ?? null, roleLocked: cachedRole?.roleLocked ?? false, collaborators: cachedRole?.collaborators ?? [] })
    costStore.set({ costTotal: 0, tokensTotal: 0, turnBaseTokens: 0, turnBaseCost: 0 })
    if (cachedPlan === undefined || !cachedRole) {
      void import('./store/session').then(async ({ fetchConversationMessages }) => {
        const detail = await fetchConversationMessages(convId, { limit: MSG_PAGE_SIZE })
        if (detail && activeConvIdRef.current === convId) applyConvDetail(convId, detail)
      })
    }
  }
  const switchConvRef = useRef(switchConv)
  switchConvRef.current = switchConv
  const restoreConvTriedRef = useRef(false)
  useEffect(() => {
    if (restoreConvTriedRef.current || conversationsLoading) return
    if (activeConvId) {
      restoreConvTriedRef.current = true
      return
    }
    if (conversations.length === 0) return
    restoreConvTriedRef.current = true
    const saved = readActiveConvId()
    if (saved && conversations.some((c) => c.id === saved)) switchConvRef.current(saved)
  }, [activeConvId, conversations, conversationsLoading])

                                                           
  const [optimizing, setOptimizing] = useState(false)
  const startOptimize = async () => {
    if (optimizing || status !== 'open') return
    const convId = activeConvId
    if (!convId) {
      toast('请先打开一个会话', 'error')
      return
    }
    setOptimizing(true)
    try {
      const r = await apiFetch('/api/optimize-session', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
                                                              
        signal: AbortSignal.timeout(120_000),
        body: JSON.stringify({ conv_id: convId, project_id: activeProjectId || undefined }),
      })
      const data = (await r.json()) as {
        ok: boolean
        conversation_id?: string
        title?: string
        message?: string
      }
      if (!data.ok || !data.conversation_id) {
        toast(data.message || '系统优化分析失败', 'error')
        return
      }
                                              
                                                         
      sessionStore.set({ optimizeReportsVersion: sessionStore.get().optimizeReportsVersion + 1 })
      void fetchConversations()
      toast(`已生成系统优化分析「${data.title ?? ''}」，可在侧栏「系统优化」查看`, 'success')
    } catch {
      toast('系统优化分析失败')
    } finally {
      setOptimizing(false)
    }
  }

                                                  
  const [evolvePlan, setEvolvePlan] = useState<{
    plan: { summary: string; label: string; changes: Array<{ file: string; diff: string; reason: string }> }
    convId: string
  } | null>(null)
  const [evolveProgress, setEvolveProgress] = useState<{
    stage: string; message: string; detail?: Record<string, unknown>
  } | null>(null)
  const [evolveRestartReady, setEvolveRestartReady] = useState(false)
  const [isEvolveRestarting, setIsEvolveRestarting] = useState(false)
  const [isApplying, setIsApplying] = useState(false)

  const handleEvolveApply = async (plan: { summary: string; label: string; changes: Array<{ file: string; diff: string; reason: string }> }) => {
    if (isApplying || !evolvePlan) return
    setIsApplying(true)
    setEvolveProgress({ stage: 'submitting', message: '正在提交代码修改计划...' })
    try {
      const r = await apiFetch('/api/evolve/apply', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ conv_id: evolvePlan.convId, plan }),
      })
      const data = await r.json()
      if (data.status === 'ready') {
        setEvolveProgress({ stage: 'ready_restart', message: '全部测试通过，等待重启确认' })
        setEvolveRestartReady(true)
        setIsEvolveRestarting(true)
      } else {
        setEvolveProgress({ stage: 'error', message: data.message || '进化管线失败' })
        toast(data.message || '进化管线失败', 'error')
      }
    } catch {
      setEvolveProgress({ stage: 'error', message: '网络错误' })
      toast('提交失败', 'error')
    } finally {
      setIsApplying(false)
    }
  }

  const handleEvolveRestart = async () => {
    setIsEvolveRestarting(true)
    setEvolveRestartReady(false)
    setEvolveProgress({ stage: 'restarting', message: '正在重启后端...' })

                           
    const win = window as unknown as { electronAPI?: { restartBackend?: () => Promise<{ success: boolean; error?: string }>; getBackendMode?: () => Promise<{ selfManaged: boolean }> } }
    if (win.electronAPI?.restartBackend) {
      try {
                    
        let selfManaged = false
        if (win.electronAPI.getBackendMode) {
          try {
            const mode = await win.electronAPI.getBackendMode()
            selfManaged = mode.selfManaged
          } catch {          }
        }

        if (!selfManaged) {
                          
          setEvolveProgress({
            stage: 'manual_restart',
            message: '当前为 Dev 模式（concurrently 管理后端），diff 已应用，请手动重启后端后再点击「完成重启」按钮。',
          })
          setIsEvolveRestarting(false)
          return
        }

        const result = await win.electronAPI.restartBackend()
        if (result.success) {
                         
          await finalizeAfterRestart()
        } else {
          setEvolveProgress({ stage: 'error', message: `重启失败: ${result.error || '未知错误'}` })
          setIsEvolveRestarting(false)
          toast('后端重启失败，请手动重启', 'error')
        }
      } catch (e) {
        setEvolveProgress({ stage: 'error', message: `重启异常: ${String(e)}` })
        setIsEvolveRestarting(false)
      }
    } else {
      // 无 Electron API（非桌面环境）
      setEvolveProgress({
        stage: 'manual_restart',
        message: '当前非桌面环境，请手动重启后端。重启后点击下方「完成重启」按钮。',
      })
      setIsEvolveRestarting(false)
    }
  }

  const finalizeAfterRestart = async () => {
    if (!evolvePlan) return
    try {
      const files = evolvePlan.plan.changes.map((c: { file: string }) => c.file)
      const r = await apiFetch('/api/evolve/finalize', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          summary: evolvePlan.plan.summary,
          label: evolvePlan.plan.label,
          files,
        }),
      })
      const data = await r.json()
      if (data.ok) {
        setEvolveProgress({ stage: 'done', message: `重启完成 ✓ (${data.tag})` })
        toast('后端已重启，进化成功！', 'success')
      } else {
        setEvolveProgress({ stage: 'error', message: `打标失败: ${data.error}` })
      }
    } catch {
      setEvolveProgress({ stage: 'error', message: 'finalize 网络错误' })
    } finally {
      setIsEvolveRestarting(false)
      // 延迟清除进化状态
      setTimeout(() => {
        setEvolvePlan(null)
        setEvolveProgress(null)
        setEvolveRestartReady(false)
      }, 5000)
    }
  }

  const handleEvolveRollback = async () => {
    try {
      const r = await apiFetch('/api/evolve/rollback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      })
      const data = await r.json()
      if (data.ok) {
        toast(`已回滚到 ${data.tag}`, 'success')
        setEvolvePlan(null)
        setEvolveProgress(null)
        setEvolveRestartReady(false)
        setIsEvolveRestarting(false)
      } else {
        toast(data.error || '回滚失败', 'error')
      }
    } catch {
      toast('回滚失败', 'error')
    }
  }

  // ── 一键重启（系统优化会话）：提交快照 → 打包 → 打发布版本 → 重启后端 → 刷新界面 ──
  // 发布版本保留最近 5 个（git tag），可在「版本」下拉选择恢复。
  const [evolveBusy, setEvolveBusy] = useState(false)
  const [versionOpen, setVersionOpen] = useState(false)
  const [versions, setVersions] = useState<EvolveVersion[]>([])
  // 当前会话是否为系统优化会话（skill=optimization）→ 显示一键重启工具
  const isOptimizeConv = !!activeConvId && conversations.some((c) => c.id === activeConvId && c.skill === 'optimization')

  // 点击空白关闭版本下拉
  useEffect(() => {
    if (!versionOpen) return
    const onDown = (e: MouseEvent) => {
      const t = e.target as HTMLElement
      if (t.closest('.evolve-tools')) return
      setVersionOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [versionOpen])

  // 重启后端（Electron 桥：杀旧 → 清 8765 → 拉起新）→ 重载页面加载新产物
  const restartAndReload = async (): Promise<boolean> => {
    const win = window as unknown as { electronAPI?: { restartBackend?: () => Promise<{ success: boolean; error?: string }> } }
    if (!win.electronAPI?.restartBackend) {
      toast('非桌面环境，请手动重启应用', 'error')
      return false
    }
    try {
      const r = await win.electronAPI.restartBackend()
      if (!r.success) {
        toast(`后端重启失败：${r.error || '未知错误'}（请手动重启应用）`, 'error')
        return false
      }
      window.location.reload()
      return true
    } catch {
      toast('后端重启异常，请手动重启应用', 'error')
      return false
    }
  }

  const handleOneClickRestart = async () => {
    if (evolveBusy || status !== 'open') return
    const ok = await confirmDialog({
      title: '一键重启',
      message: '将提交当前代码快照 → 重新打包（vite build）→ 打发布版本号（保留最近 5 个）→ 重启后端并刷新界面，确认执行？',
      okText: '一键重启',
    })
    if (!ok) return
    setEvolveBusy(true)
    try {
      const r = await evolveRestart()
      if (!r.ok) {
        toast(r.message || '一键重启失败', 'error')
        return
      }
      toast(`打包完成，已发布版本 ${r.tag}`, 'success')
      await restartAndReload()
    } catch {
      toast('一键重启失败', 'error')
    } finally {
      setEvolveBusy(false)
    }
  }

  const toggleVersions = async () => {
    if (evolveBusy) return
    if (!versionOpen) setVersions(await fetchEvolveVersions())
    setVersionOpen((v) => !v)
  }

  const handleRestoreVersion = async (v: EvolveVersion) => {
    setVersionOpen(false)
    const ok = await confirmDialog({
      title: '恢复到发布版本',
      message: `恢复到「${v.label || v.tag}」？当前未提交的代码改动将先暂存（git stash list 可找回），恢复后重新打包并重启后端。`,
      danger: true,
      okText: '恢复并重启',
    })
    if (!ok) return
    setEvolveBusy(true)
    try {
      const r = await evolveRestore(v.tag)
      if (!r.ok) {
        toast(r.message || '恢复失败', 'error')
        return
      }
      toast(`已恢复到 ${r.tag}`, 'success')
      await restartAndReload()
    } catch {
      toast('恢复失败', 'error')
    } finally {
      setEvolveBusy(false)
    }
  }

                                                                 
                                          
  const [followLatest, setFollowLatest] = useState(true)
  const [olderAvailable, setOlderAvailable] = useState(false)
  const convEpochRef = useRef<Map<string, number>>(new Map())
  const convEpoch = useCallback((convId: string) => convEpochRef.current.get(convId) ?? 0, [])
  const bumpConvEpoch = useCallback((convId: string) => {
    convEpochRef.current.set(convId, (convEpochRef.current.get(convId) ?? 0) + 1)
  }, [])

  const markHasMore = useCallback((convId: string, hasMore: boolean) => {
    setConvHasMore(convId, hasMore)
    if (activeConvIdRef.current === convId) setOlderAvailable(hasMore)
  }, [])

  const applyConvDetail = (convId: string, detail: ConversationDetail) => {
    restoreConversationMessages(convId, detail.messages ?? [], {
      adoptDraft: !detail.turn_done && !detail.abort_reason && !detail.gate && detail.turn_running === true,
      abortReason: detail.abort_reason,
    })
    if (detail.turn_done || detail.abort_reason) {
      finalizeStreamingForConfirm(convId)
      setRunningConvId(convId, false)
      delete steerFlightRef.current[convId]
      if (activeConvIdRef.current === convId) {
        pipelineStore.set({ running: false })
        flushPendingSteersRef.current(convId)
      }
    } else if (!detail.gate && (detail.mode || detail.turn_running)) {
      setRunningConvId(convId, true)
      if (activeConvIdRef.current === convId) pipelineStore.set({ running: true })
    }
    if (activeConvIdRef.current === convId) {
      setFollowLatest(true)
    }
    // 分页详情带 has_more（是否还有更早消息）；全量补拉不带该字段 → 视为已到最早
    markHasMore(convId, detail.has_more === true)
                                                   
                                                            
    const patch: Record<string, unknown> = {}
    if (detail.mode) patch.mode = detail.mode
    // 新会话后端不落编排状态（active_role 为空）→ 默认选中大哥（main）；
    // 已有会话则恢复后端真实值（后端 state 默认即 main）
    patch.activeRole = detail.active_role || 'main'
    patch.roleLocked = detail.role_locked ?? false
    cacheRoleStateForConv(convId, {
      activeRole: (detail.active_role || 'main') as RoleKey,
      roleLocked: detail.role_locked ?? false,
      collaborators: getCachedRoleStateForConv(convId)?.collaborators ?? [],
    })
                                                       
                                            
    if (detail.gate === 'wait_confirm') {
      patch.needSplit = detail.need_split ?? false
    }
    if (Object.keys(patch).length > 0) pipelineStore.set(patch)
                                                          
    applyConvDetailPlan(convId, detail.plan_list)
    if (detail.cost_total) costStore.set({ costTotal: detail.cost_total })
    if (activeConvIdRef.current === convId) setShowScrollBottom(false)
  }

  const ensureRecentWindow = async (convId: string) => {
    const { fetchConversationMessages } = await import('./store/session')
    const epoch = convEpoch(convId)
    try {
      const detail = await fetchConversationMessages(convId, { limit: MSG_PAGE_SIZE })
      if (!detail || isApiError(detail) || activeConvIdRef.current !== convId || convEpoch(convId) !== epoch) return
      applyConvDetail(convId, detail)
      let guard = 0
      while (
        activeConvIdRef.current === convId
        && convEpoch(convId) === epoch
        && convTurnCount(convId) < TURN_KEEP_LIMIT
        && getConvHasMore(convId)
        && guard++ < 8
      ) {
        const oldestId = firstLoadedId(convId)
        if (oldestId == null) break
        const older = await fetchConversationMessages(convId, { beforeId: oldestId, limit: MSG_PAGE_SIZE })
        if (!older || isApiError(older) || activeConvIdRef.current !== convId || convEpoch(convId) !== epoch) break
        const rows = older.messages ?? []
        if (rows.length === 0) {
          markHasMore(convId, false)
          break
        }
        prependOlderMessages(convId, rows, { pan: false })
        markHasMore(convId, older.has_more === true)
      }
    } finally {
      if (activeConvIdRef.current === convId) {
        pinWindowToTail(convId)
        atBottomRef.current = true
        setShowScrollBottom(false)
      }
    }
  }

                                              
                                              
                        
  useWsEvent('replay_gap', async () => {
    if (!activeConvId) return
    const { fetchConversationMessages } = await import('./store/session')
    // 增量补拉（游标 = 已加载的最新一条落库消息 id），避免断线补拉拉全量历史
    let cursor: number | null = null
    for (const m of messagesStore.get().byConv[activeConvId] ?? []) {
      const n = numericMsgId(m.id)
      if (n != null && (cursor == null || n > cursor)) cursor = n
    }
    if (cursor == null) {
      const detail = await fetchConversationMessages(activeConvId, { limit: MSG_PAGE_SIZE })
      if (!detail) return
      applyConvDetail(activeConvId, detail)
    } else {
      // 断线期间消息可能超过一页（单页上限 500）→ 以最新 id 为游标持续续拉直至取完；
      // 游标严格递增保证终止，不设轮数上限（不遗漏断线期间的消息）
      for (;;) {
        if (sessionStore.get().activeConvId !== activeConvId) return // 已切换会话
        const detail = await fetchConversationMessages(activeConvId, { afterId: cursor, limit: 500 })
        if (!detail || isApiError(detail)) break
        applyConvDetail(activeConvId, detail)
        const rows = detail.messages ?? []
        if (rows.length < 500) break
        let next: number | null = null
        for (const r of rows) {
          const n = numericMsgId(String(r.id ?? ''))
          if (n != null && (next == null || n > next)) next = n
        }
        if (next == null || next <= cursor) break
        cursor = next
      }
    }
    toast('连接已恢复，断线期间的部分事件已从后端补齐', 'success')
  }, true)

                                              
                                                  
  useEffect(() => {
    if (!activeConvId || status !== 'open') return
    void ensureRecentWindow(activeConvId)
  }, [activeConvId, status])

  useEffect(() => {
    setOlderAvailable(activeConvId ? getConvHasMore(activeConvId) : false)
  }, [activeConvId])

                                                 
                                              
                                                         
                                                    
                                                      
                                
  const prevWsStatus = useRef(status)
  useEffect(() => {
    const wasOpen = prevWsStatus.current === 'open'
    prevWsStatus.current = status
    if (status !== 'open' || wasOpen) return
    // v3.74：WS 首次 open 即后端就绪信号——启动期拉取失败时在此补拉
    if (!isBootstrapDone()) void ensureBootstrapData()
  }, [status])

  const collectImageFiles = (files: FileList | File[] | null) => {
    if (!files) return
    const push = (f: File) => {
      if (pendingImages.length >= 4) return
      if (!f.type.startsWith('image/')) return
      const reader = new FileReader()
      reader.onload = () => {
        if (typeof reader.result === 'string') {
          setPendingImages((prev) => (prev.length >= 4 ? prev : [...prev, reader.result as string]))
        }
      }
      reader.readAsDataURL(f)
    }
    Array.from(files).forEach(push)
  }
                                                    
                                             
                                                                                
                                                
  const onPickAttachments = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files
    if (files && files.length > 0) {
      const imgs: File[] = []
      const others: { name: string; path: string }[] = []
      Array.from(files).forEach((f) => {
        if (f.type.startsWith('image/')) imgs.push(f)
        else {
          const p = (f as File & { path?: string }).path || f.name
          others.push({ name: f.name, path: p })
        }
      })
      if (imgs.length > 0) collectImageFiles(imgs)
      if (others.length > 0) {
        const added = others.slice(0, 10)
        setPendingFiles((prev) => {
          const merged = [...prev, ...added]
          if (merged.length > 10) {
            toast(`附件最多 10 个，超出部分已忽略`, 'info')
            return merged.slice(0, 10)
          }
          return merged
        })
      }
    }
    e.target.value = '' // 允许重复选同一文件
  }
  const removeFile = (idx: number) => {
    setPendingFiles((prev) => prev.filter((_, i) => i !== idx))
  }

                                                      
  const taRef = useRef<HTMLTextAreaElement>(null)
  const autoGrow = () => {
    const ta = taRef.current
    if (!ta) return
    ta.style.height = 'auto'
    ta.style.height = `${Math.min(ta.scrollHeight, 132)}px`
  }
  useEffect(autoGrow, [input])

  const removeImage = (idx: number) => {
    setPendingImages((prev) => prev.filter((_, i) => i !== idx))
  }

  // 应用内截图（微信式）：调主进程全屏框选，结果 dataURL 进输入框图片列表
  const applyShotResult = useCallback((r?: { canceled?: boolean; imageDataUrl?: string; error?: string }) => {
    if (!r || r.canceled) return
    if (r.error) {
      toast(r.error, 'error')
      return
    }
    if (!r.imageDataUrl) return
    if (pendingImages.length >= 4) {
      toast('图片最多 4 张，超出部分已忽略', 'info')
      return
    }
    const url = r.imageDataUrl
    setPendingImages((prev) => (prev.length >= 4 ? prev : [...prev, url]))
  }, [pendingImages])

  const handleScreenshot = useCallback(async () => {
    const api = (window as unknown as {
      electronAPI?: { startScreenshot?: () => Promise<{ canceled?: boolean; imageDataUrl?: string; error?: string }> }
    }).electronAPI
    if (!api?.startScreenshot) {
      toast('截图功能仅在桌面端可用', 'info')
      return
    }
    if (status !== 'open') {
      toast('等待连接就绪后再截图', 'info')
      return
    }
    let r: { canceled?: boolean; imageDataUrl?: string; error?: string } | undefined
    try {
      r = await api.startScreenshot()
    } catch {
      r = undefined
    }
    applyShotResult(r)
  }, [status, applyShotResult])

  // 全局截图快捷键（Ctrl+Alt+A 等）触发的结果：主进程截图完成后推送，入队待发送
  useEffect(() => {
    const api = (window as unknown as {
      electronAPI?: { onScreenshotCaptured?: (cb: (r: { canceled?: boolean; imageDataUrl?: string; error?: string }) => void) => () => void }
    }).electronAPI
    if (!api?.onScreenshotCaptured) return
    const unsub = api.onScreenshotCaptured((r) => {
      if (status !== 'open') {
        toast('等待连接就绪后再截图', 'info')
        return
      }
      applyShotResult(r)
    })
    return unsub
  }, [status, applyShotResult])

  // 查询实际注册的全局快捷键（含冲突降级状态），用于按钮提示与冲突提示
  const [shotInfo, setShotInfo] = useState<ShotShortcutInfo | null>(null)
  const shotConflictShownRef = useRef(false)
  useEffect(() => {
    const api = (window as unknown as { electronAPI?: ElectronAPI }).electronAPI
    if (!api?.getScreenshotShortcutInfo) return
    void api.getScreenshotShortcutInfo().then((info) => {
      setShotInfo(info)
      // 冲突要可见：默认键被占自动降级时，一次性明确告知（现状最缺的一环）
      if (!shotConflictShownRef.current && (info.source === 'fallback' || info.source === 'fallback-custom') && info.active) {
        shotConflictShownRef.current = true
        toast(`${info.fallbackFrom} 已被其他应用占用，截图快捷键临时改用 ${info.active}，可在设置中自定义`, 'info')
      }
    }).catch(() => undefined)
    const unsub = api.onScreenshotShortcutChanged?.((info) => setShotInfo(info))
    return () => unsub?.()
  }, [])
  const shotTitle = shotInfo?.source === 'fallback' || shotInfo?.source === 'fallback-custom'
    ? `截图（${shotInfo.active ?? '无全局键'}，${shotInfo.fallbackFrom ?? '默认键'} 已被占用，可在设置中自定义）`
    : `截图（${shotInfo?.active ?? 'Ctrl+Alt+A'} / Ctrl+Shift+S）`
  // Ctrl+Shift+S 快捷截图（与输入框按钮等效）
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.shiftKey && !e.altKey && !e.metaKey && /^s$/i.test(e.key)) {
        e.preventDefault()
        void handleScreenshot()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [handleScreenshot])
                                                                 
                                                                             
                             
  const taskRunning = usePipelineRunning()
  const confirm = usePipelineConfirm()
  const running = taskRunning && !confirm
  const activityCount = useActivityCount()
  const lastMessage = lastRenderedMessage(messages)
  const showWorkingHint = running && activityCount === 0 && !lastMessage?.streaming

                                                          
  const chatRef = useRef<HTMLDivElement>(null)
  const atBottomRef = useRef(true)
  const [showScrollBottom, setShowScrollBottom] = useState(false)
  const [copiedId, setCopiedId] = useState<string | null>(null)
  // ===== 消息区窗口平移（上下按需加载）=====
  const [loadingOlder, setLoadingOlder] = useState(false)
  const loadOlderBusyRef = useRef(false)
  const panLockRef = useRef(0)
  // 窗口平移前后的消息级锚点（保持阅读位置）；键为会话 id，切换会话即失效
  const anchorRef = useRef<{ convId: string; msgId: string; offsetTop: number } | null>(null)
  // 定位跳转的待办标记（附近一页渲染完成后滚动定位）
  const pendingJumpIdRef = useRef<string | null>(null)
  const heightGuardRef = useRef<AboveViewportHeightGuard | null>(null)
                                             
                            
  const SCROLL_FOLLOW_THRESHOLD = 24
                                                       
                    
  // 用户消息锚点索引（FlowPanel「对话」页签专用）：后端返回最近 500 条 user 消息
  // (id, 摘要)，含未加载进窗口的更早轮次 → 点击条目经 around_id 取附近一页后定位。
  // 迷你地图点位（v3.98 起）不再使用该索引，改由窗口消息 1:1 生成。v3.92 修页签「显示不全」三个缺口：
  // ① 不再依赖 WS open（REST 不需要连接态），切会话即拉；
  // ② 失败退避重试 + WS 重新 open 补拉——修「拉取失败后静默回退只剩当前窗口」；
  // ③ 窗口内出现索引未覆盖的更新 user 消息（本轮发送）时自动刷新——修「会话期间
  //   新发消息不进索引」。msg_type 非 normal 的 user 行被索引有意排除，用「目标
  //   id 去重」防止其对空索引/旧尾部反复触发刷新。
  const [turnIndex, setTurnIndex] = useState<TurnIndexItem[]>([])
  const turnIndexSeqRef = useRef(0)
  const turnIndexFetchRef = useRef<{ convId: string; at: number }>({ convId: '', at: 0 })
  const refreshTurnIndex = useCallback(async (convId: string): Promise<TurnIndexItem[] | null> => {
    const seq = ++turnIndexSeqRef.current
    const turns = await fetchConversationMessageIndex(convId)
    if (turns) {
      turnIndexFetchRef.current = { convId, at: Date.now() }
      if (seq === turnIndexSeqRef.current) setTurnIndex(turns)
    }
    return turns
  }, [])
  useEffect(() => {
    if (!activeConvId) return
    const fetched = turnIndexFetchRef.current
    if (fetched.convId === activeConvId && Date.now() - fetched.at < 300) return
    turnIndexSeqRef.current++ // 使在途 refreshTurnIndex 的过期写入失效
    let cancelled = false
    setTurnIndex([])
    const attempt = async (delayMs: number, retriesLeft: number): Promise<void> => {
      if (delayMs > 0) await new Promise((r) => setTimeout(r, delayMs))
      if (cancelled) return
      const turns = await fetchConversationMessageIndex(activeConvId)
      if (cancelled) return
      if (turns) {
        turnIndexFetchRef.current = { convId: activeConvId, at: Date.now() }
        setTurnIndex(turns)
        return
      }
      if (retriesLeft > 0) await attempt(300, retriesLeft - 1)
    }
    void attempt(0, 2)
    return () => {
      cancelled = true
    }
  }, [activeConvId])
  useEffect(() => {
    if (status !== 'open' || !activeConvId) return
    const fetched = turnIndexFetchRef.current
    if (fetched.convId === activeConvId && Date.now() - fetched.at < 2000) return
    void refreshTurnIndex(activeConvId)
  }, [status, activeConvId, refreshTurnIndex])
  const newestWindowUserMsgId = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === 'user') return String(messages[i].id)
    }
    return ''
  }, [messages])
  const turnIndexRefreshTargetRef = useRef('')
  useEffect(() => {
    if (!activeConvId || !newestWindowUserMsgId) return
    const tail = turnIndex.length > 0 ? turnIndex[turnIndex.length - 1] : null
    if (tail) {
      const tailNum = Number(tail.id)
      const winNum = Number(newestWindowUserMsgId)
      const covered =
        tail.id === newestWindowUserMsgId ||
        (Number.isFinite(tailNum) && Number.isFinite(winNum) && tailNum >= winNum)
      if (covered) return
    }
    const target = `${activeConvId}:${newestWindowUserMsgId}`
    if (turnIndexRefreshTargetRef.current === target) return
    const timer = setTimeout(() => {
      turnIndexRefreshTargetRef.current = target
      void refreshTurnIndex(activeConvId)
    }, 400)
    return () => clearTimeout(timer)
  }, [activeConvId, newestWindowUserMsgId, turnIndex, refreshTurnIndex])
  const [dots, setDots] = useState<{ pct: number; firstLine: string; groupIndex: number; h: number }[]>([])
  const [activeDot, setActiveDot] = useState<number | null>(null)
  const dotTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const LOAD_EDGE_PX = 64
  const MIN_PAN_GAP_MS = 140

  const panOlder = (convId: string): boolean => {
    const el = chatRef.current
    const anchor = el ? captureMessageAnchor(el) : null
    if (!panWindowOlder(convId)) return false
    anchorRef.current = anchor ? { convId, ...anchor } : null
    panLockRef.current = Date.now()
    atBottomRef.current = false
    setShowScrollBottom(true)
    setFollowLatest(false)
    return true
  }

  const panNewer = (convId: string): boolean => {
    const el = chatRef.current
    const anchor = el ? captureMessageAnchor(el) : null
    if (!panWindowNewer(convId)) return false
    anchorRef.current = anchor ? { convId, ...anchor } : null
    panLockRef.current = Date.now()
    const atTail = isWindowAtTail(convId)
    setFollowLatest(atTail)
    if (!atTail) {
      atBottomRef.current = false
      setShowScrollBottom(true)
    }
    return true
  }

  // 向上加载：先在已加载数据里平移；数据不足以更早时才请求后端一页
  const loadOlder = useCallback(async () => {
    const convId = activeConvIdRef.current
    const el = chatRef.current
    if (!convId || !el) return
    if (loadOlderBusyRef.current) return
    if (panOlder(convId)) return
    if (!getConvHasMore(convId)) return
    const oldestId = firstLoadedId(convId)
    if (oldestId == null) return
    loadOlderBusyRef.current = true
    setLoadingOlder(true)
    const epoch = convEpoch(convId)
    try {
      const { fetchConversationMessages } = await import('./store/session')
      const detail = await fetchConversationMessages(convId, { beforeId: oldestId, limit: MSG_PAGE_SIZE })
      if (!detail || isApiError(detail) || activeConvIdRef.current !== convId || convEpoch(convId) !== epoch) return
      markHasMore(convId, detail.has_more === true)
      const rows = detail.messages ?? []
      if (rows.length === 0) return
      const box = chatRef.current
      const anchor = box ? captureMessageAnchor(box) : null
      const added = prependOlderMessages(convId, rows)
      if (added > 0) {
        anchorRef.current = anchor ? { convId, ...anchor } : null
        panLockRef.current = Date.now()
        atBottomRef.current = false
        setShowScrollBottom(true)
        setFollowLatest(false)
      }
    } finally {
      loadOlderBusyRef.current = false
      setLoadingOlder(false)
    }
  }, [convEpoch, markHasMore])

  // 向下加载：窗口向更新方向平移（数据已在内存，无需请求）
  const loadNewer = useCallback(() => {
    const convId = activeConvIdRef.current
    if (!convId) return
    if (Date.now() - panLockRef.current < MIN_PAN_GAP_MS) return
    panNewer(convId)
  }, [])

  const onChatScroll = () => {
    const el = chatRef.current
    if (!el) return
    const convId = activeConvIdRef.current ?? ''
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight
    const nearBottom = el.clientHeight > 0 && distance < SCROLL_FOLLOW_THRESHOLD
    atBottomRef.current = nearBottom
    setShowScrollBottom(!nearBottom)
    setViewportAtBottom(convId, nearBottom)
    if (el.clientHeight > 0 && el.scrollHeight <= el.clientHeight + 1) return
    if (Date.now() - panLockRef.current < MIN_PAN_GAP_MS) return
    if (el.scrollTop <= LOAD_EDGE_PX) void loadOlder()
    if (nearBottom && convId && !isWindowAtTail(convId)) loadNewer()
  }

  const scrollToBottom = () => {
    const convId = activeConvIdRef.current
    const el = chatRef.current
    atBottomRef.current = true
    setShowScrollBottom(false)
    setFollowLatest(true)
    if (convId) {
      pinWindowToTail(convId)
      setViewportAtBottom(convId, true)
    }
    if (el) el.scrollTop = el.scrollHeight
  }

  const pinChatOnSend = () => {
    const convId = activeConvIdRef.current
    atBottomRef.current = true
    setShowScrollBottom(false)
    setFollowLatest(true)
    if (convId) {
      pinWindowToTail(convId)
      setViewportAtBottom(convId, true)
    }
  }

  // 触顶/触底后 scrollTop 不再变化，scroll 事件到此为止：继续滚动由 wheel 驱动加载
  useEffect(() => {
    const el = chatRef.current
    if (!el) return
    const onWheel = (e: WheelEvent) => {
      if (el.clientHeight > 0 && el.scrollHeight <= el.clientHeight + 1) return
      if (Date.now() - panLockRef.current < MIN_PAN_GAP_MS) return
      if (e.deltaY < 0) {
        if (el.scrollTop <= LOAD_EDGE_PX) void loadOlder()
        return
      }
      const convId = activeConvIdRef.current
      const distance = el.scrollHeight - el.scrollTop - el.clientHeight
      if (distance < SCROLL_FOLLOW_THRESHOLD && convId && !isWindowAtTail(convId)) loadNewer()
    }
    el.addEventListener('wheel', onWheel, { passive: true, capture: true })
    return () => el.removeEventListener('wheel', onWheel, true)
  }, [loadOlder, loadNewer])

  useEffect(() => {
    const el = chatRef.current
    if (el && atBottomRef.current) el.scrollTop = el.scrollHeight
  }, [confirm])

  const copyMsg = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedId(id)
      setTimeout(() => setCopiedId((c) => (c === id ? null : c)), 1500)
    } catch {
                     
    }
  }

                                                      
                                                                        
  const onRetractMsg = (m: ChatMessage) => {
    const convId = m.convId || activeConvId
    if (!convId) return
    send({ type: 'delete_message', conversation_id: convId, client_msg_id: m.clientId ?? m.id })
    removeFailedMessage(convId, m.id)
    setInput(m.sentText ?? m.content)
    setPendingImages(m.images ?? [])
    setPendingFiles((m.attachments ?? []).map((a) => ({ name: a.name, path: a.path })))
  }

  const onResendMsg = (m: ChatMessage) => {
    const convId = m.convId || activeConvId
    if (!convId) return
    send({ type: 'delete_message', conversation_id: convId, client_msg_id: m.clientId ?? m.id })
    removeFailedMessage(convId, m.id)
    sendChatContent(m.content, {
      convId,
      sendContent: m.sentText ?? m.content,
      images: m.images,
      files: (m.attachments ?? []).map((a) => ({ path: a.path })),
      role: pipelineStore.get().activeRole,
    })
  }

  const [folding, setFolding] = useState(false)
  const onManualFold = () => {
    if (status !== 'open' || folding) return
    const convId = activeConvId
    if (!convId || messages.length === 0) return
    setFolding(true)
    const ok = send({ type: 'manual_fold', conversation_id: convId })
    if (!ok) setFolding(false)
                                                   
    setTimeout(() => setFolding(false), 10000)
  }

  const [reshaping, setReshaping] = useState(false)
  const onExperienceReshape = () => {
    if (status !== 'open' || reshaping) return
    setReshaping(true)
    const ok = send({ type: 'experience_reshape', conversation_id: activeConvId ?? '' })
    if (!ok) setReshaping(false)
    setTimeout(() => setReshaping(false), 180000)
  }

                                        
                                                                  
  const [clearingCtx, setClearingCtx] = useState(false)
  const handleClearContext = async () => {
    if (status !== 'open' || clearingCtx) return
    const convId = activeConvId
    if (!convId || messages.length === 0) return
    const ok = await confirmDialog({
      title: '清空上下文',
      message: `将删除本会话（${convId}）的全部对话记录，不可恢复（会话本身与项目关系保留）；进行中的技能/协作流程将一并结束。确认清空？`,
      okText: '清空',
      danger: true,
    })
    if (!ok) return
    setClearingCtx(true)
    try {
      const done = await clearConversationContext(convId)
      if (!done) {
        toast('清空失败，请查看后端日志', 'error')
        return
      }
      bumpConvEpoch(convId)
      clearConversationMessages(convId)
      markHasMore(convId, false)
      resetPipelineForConv()
      // 技能实例已由后端随清空结束（aborted 终态）→ 协作状态 store 即时刷新，
      // 工作流页签不再短暂显示旧的激活快照
      void fetchCollabStatus(convId)
      // 锚点信息一并清空：滚动条迷你地图与右侧「活动-对话」页签共用 turnIndex
      // 轮次索引，后端消息已删除，若不同步置空会残留全部旧锚点（滚动条导航点 +
      // 对话页签列表）。recalcDots 对空索引提前返回，故 dots 须显式清空。
      turnIndexSeqRef.current++ // 使在途索引拉取的过期写入失效
      setTurnIndex([])
      setDots([])
      setActiveDot(null)
      turnIndexRefreshTargetRef.current = '' // 允许后续新消息重新触发索引刷新
      toast('已清空上下文', 'success')
    } catch {
      toast('清空失败，请查看后端日志', 'error')
    } finally {
      setClearingCtx(false)
    }
  }

                                               
                                                                  
                                                      
                                                         
  const [stopping, setStopping] = useState(false)
  const onStopTurn = async () => {
    if (status !== 'open' || stopping) return
    const convId = activeConvId
    if (!convId) return
    const sent = send({ type: 'stop', conversation_id: convId })
    if (!sent) setStopping(false)
    else {
      setStopping(true)
      setTimeout(() => setStopping(false), 30000)
    }
  }

  const onStopTool = (toolCallId: string) => {
    const convId = activeConvId
    if (status !== 'open' || !convId || !toolCallId) return
    send({ type: 'tool_stop', conversation_id: convId, tool_call_id: toolCallId })
  }
                                               

                                                       
                                                        
  const messageGroups = useMemo(() => {
    return groupMessages(messages)
  }, [messages])

  const lastUserId = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === 'user') return messages[i].id
    }
    return ''
  }, [messages])

                                                           
  // v3.98：迷你地图点位与展示区轮次 1:1——按当前窗口消息组（一轮=一个组，组首为用户提问）
  // 逐组生成（DOM 实测定位），无插值、不引用全量轮次索引；窗口滑动/翻页后点位随之变化。
  const recalcDots = useCallback(() => {
    const el = chatRef.current
    if (!el) return
    if (messageGroups.length === 0) {
      // 窗口已空（如清空上下文后）：导航点一并清空而不是保留旧点位。
      // 用函数式更新防止与中间渲染被动 effect 的过期 setDots 竞争时被复活
      // （消息先清空、索引后清空的两帧间隙会重算出旧锚点兜底点位）。
      setDots((prev) => (prev.length > 0 ? [] : prev))
      return
    }
    const total = el.scrollHeight - el.clientHeight
    const n = messageGroups.length
    const res = messageGroups.map((g, idx) => {
      const target = el.querySelector(`[data-msg-group="${idx}"]`) as HTMLElement | null
      let pct = 0
      if (target) {
        const rect = target.getBoundingClientRect()
        const crect = el.getBoundingClientRect()
        const msgTop = rect.top - crect.top + el.scrollTop
        pct = total > 0 ? (msgTop / total) * 100 : ((idx + 1) / (n + 1)) * 100
      } else {
        pct = ((idx + 1) / (n + 1)) * 100
      }
      const head = g.messages.find((m) => m.role === 'user') ?? g.messages[0]
      const snippet = (head?.content || '').replace(/\s+/g, ' ').trim().slice(0, 60)
      return { pct, firstLine: snippet || '（无内容）', groupIndex: idx }
    })
    const trackPx = el.clientHeight * 0.85
    const dotH = Math.max(1, Math.min(5, Math.round(trackPx / n) - 2))
    setDots(res.map((d) => ({ ...d, h: dotH })))
  }, [messageGroups])

                                
  useEffect(() => {
    const el = chatRef.current
    if (!el) return
    recalcDots()
    el.addEventListener('scroll', recalcDots)
    return () => el.removeEventListener('scroll', recalcDots)
  }, [recalcDots])

                                                            
  const scrollToMessage = (groupIndex: number) => {
    const el = chatRef.current
    if (!el) return
    const group = el.querySelector(`[data-msg-group="${groupIndex}"]`) as HTMLElement | null
    if (!group) return
    const offsetOf = (node: HTMLElement) => {
      const rect = node.getBoundingClientRect()
      const crect = el.getBoundingClientRect()
      return rect.top - crect.top + el.scrollTop
    }
    el.scrollTo({ top: Math.max(0, offsetOf(group) - 16), behavior: 'auto' })
    atBottomRef.current = false
    setShowScrollBottom(true)
    // 渲染后内容高度可能仍在变化（Markdown/图片/折叠）或滚动被夹在底部：
    // 下一帧复测一次，目标未顶到容器顶部且还能继续滚时再对齐一次
    requestAnimationFrame(() => {
      const node = el.querySelector(`[data-msg-group="${groupIndex}"]`) as HTMLElement | null
      if (!node) return
      const offset = node.getBoundingClientRect().top - el.getBoundingClientRect().top
      if (Math.abs(offset + 16) <= 2) return
      if (el.scrollTop >= el.scrollHeight - el.clientHeight - 2) return
      el.scrollTo({ top: Math.max(0, offsetOf(node) - 16), behavior: 'auto' })
    })
  }

  // 点击锚定定位：目标在已加载范围 → 沿用组定位；不在 → 经后端 around_id 取目标
  // 附近一页合并后再定位（需求确认的「消息不在当前已加载范围」定位路径）
  const locateMessage = async (msgId: string) => {
    const convId = activeConvId
    if (!convId) return
    anchorRef.current = null
    atBottomRef.current = false
    const idx = messageGroups.findIndex((g) => g.messages.some((m) => m.id === msgId))
    if (idx >= 0) {
      scrollToMessage(idx)
      return
    }
    const targetId = numericMsgId(msgId)
    if (targetId == null) return // 本地合成 id 无对应后端位置
    try {
      const { fetchConversationMessages } = await import('./store/session')
      const detail = await fetchConversationMessages(convId, { aroundId: targetId, limit: MSG_PAGE_SIZE * 2 })
      if (!detail || isApiError(detail) || activeConvIdRef.current !== convId) return
      // 传入定位目标：合并后窗口收敛（目标必保留），维持「稳态 10 条」的分页列表语义
      mergeAroundMessages(convId, detail.messages ?? [], String(targetId))
      markHasMore(convId, detail.has_more === true)
      setFollowLatest(isWindowAtTail(convId))
      pendingJumpIdRef.current = msgId
    } catch {
      // 定位失败静默：不打断当前阅读
    }
  }

  // layout 阶段执行（渲染后、绘制前，避免闪烁）：
  useLayoutEffect(() => {
    const el = chatRef.current
    if (!el) return
    heightGuardRef.current?.refresh()
    if (pendingJumpIdRef.current) {
      const target = pendingJumpIdRef.current
      const idx = messageGroups.findIndex((g) => g.messages.some((m) => m.id === target))
      if (idx >= 0) {
        pendingJumpIdRef.current = null
        anchorRef.current = null
        scrollToMessage(idx)
        return
      }
    }
    if (anchorRef.current) {
      const anchor = anchorRef.current
      anchorRef.current = null
      if (anchor.convId === activeConvIdRef.current) compensateToMessageAnchor(el, anchor)
      return
    }
    if (atBottomRef.current && messages.length > 0) el.scrollTop = el.scrollHeight
  }, [messages, loadingOlder, activeConvId, messageGroups])

  return (
    <div className="app-shell">
      <TitleBar />

      <div className="app-layout">
        <Sidebar onSwitchConv={switchConv} />

        <main className="chat-pane">
          {                                       
                                                       }
          <div className="chat-scroll-wrap">
          <div className="chat-area" ref={chatRef} onScroll={onChatScroll}>
            {loadingOlder && (
              <div className="older-loading" aria-hidden="true">
                <span className="older-loading-spinner" />
              </div>
            )}
            {olderAvailable && messages.length > 0 && !!activeConvId && firstLoadedId(activeConvId) != null && (
              <button
                className="older-bar"
                onClick={() => void loadOlder()}
                disabled={loadingOlder}
                title="加载更早的对话"
                aria-label="加载更早消息"
              >
                <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M8 13V3M3 8l5-5 5 5" />
                </svg>
                加载更早消息
              </button>
            )}
            {messages.length === 0 && !showWorkingHint ? (
              <p className="placeholder">
                {activeConvId ? '输入消息，开始对话' : '请先在左侧新建或选择会话'}
              </p>
            ) : (
              <>
                {messageGroups.map((g, i) => (
                  <MessageGroup
                    key={g.id}
                    group={g}
                    groupIndex={i}
                    copiedId={copiedId}
                    onCopy={copyMsg}
                    onOpenDrawer={setDrawerTask}
                    onStopTool={onStopTool}
                    lastUserId={lastUserId}
                    onRetract={onRetractMsg}
                    onResend={onResendMsg}
                  />
                ))}
                {showWorkingHint && (
                  <div className="msg msg-main msg-thinking-live" aria-live="polite">
                    <div className="msg-body">
                      <div className="msg-content-wrap">
                        <span className="msg-streaming">
                          <svg className="thinking-spinner" viewBox="0 0 16 16" aria-hidden="true">
                            <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeOpacity="0.25" strokeWidth="2" />
                            <path d="M14 8a6 6 0 0 0-6-6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                          </svg>
                          工作中…
                        </span>
                      </div>
                    </div>
                  </div>
                )}
              </>
            )}
            {                                                                
                                                                         }
            {                                                      
                                                                      
                                          }

            {                                       }
            {evolvePlan && (
              <EvolveCard
                plan={evolvePlan.plan}
                convId={evolvePlan.convId}
                onApply={handleEvolveApply}
                isApplying={isApplying}
              />
            )}
            {evolveProgress && (
              <div className={`evolve-progress evolve-progress-${evolveProgress.stage}`}>
                <div className="evolve-progress-header">
                  {evolveProgress.stage === 'done' ? '✅' : evolveProgress.stage === 'error' ? '❌' : '⚡'}
                  <span>
                    {evolveProgress.stage === 'ready_restart' ? '全部测试通过，是否重启后端？' :
                     evolveProgress.stage === 'done' ? '进化完成' :
                     evolveProgress.stage === 'error' ? '进化失败' :
                     evolveProgress.stage === 'restarting' ? '正在重启后端...' :
                     evolveProgress.stage === 'manual_restart' ? '需手动重启' :
                     '正在执行优化...'}
                  </span>
                </div>
                <div className="evolve-progress-body">
                  <p>{evolveProgress.message}</p>
                </div>
                <div className="evolve-progress-actions">
                  {evolveRestartReady && (
                    <>
                      <button className="evolve-btn evolve-btn-restart" onClick={handleEvolveRestart}>
                        🔄 立即重启
                      </button>
                      <button className="evolve-btn evolve-btn-cancel" onClick={() => {
                        setEvolveRestartReady(false)
                        setIsEvolveRestarting(false)
                        setEvolveProgress(null)
                      }}>
                        取消
                      </button>
                    </>
                  )}
                  {evolveProgress.stage === 'manual_restart' && (
                    <>
                      <button className="evolve-btn evolve-btn-restart" onClick={finalizeAfterRestart}>
                        ✅ 完成重启
                      </button>
                      <button className="evolve-btn evolve-btn-cancel" onClick={handleEvolveRollback}>
                        ↩ 回滚
                      </button>
                    </>
                  )}
                  {evolveProgress.stage === 'error' && (
                    <button className="evolve-btn evolve-btn-cancel" onClick={handleEvolveRollback}>
                      ↩ 回滚到上个版本
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>

          {                              }
          {(showScrollBottom || !followLatest) && (
            <button className="scroll-bottom-btn" onClick={scrollToBottom} title="回到最新" aria-label="回到最新">
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M8 3v10M3 8l5 5 5-5" />
              </svg>
            </button>
          )}
          {                                                     }
          {dots.length > 0 && (
            <div className="scroll-nav">
              <div className="scroll-nav-track">
                {dots.map((d, i) => (
                  <div
                    key={i}
                    className="scroll-nav-dot"
                    style={{ top: `${d.pct}%`, height: d.h < 5 ? `${d.h}px` : undefined }}
                    onClick={() => {
                      // 点位与窗口轮次 1:1：目标组必已加载，直接组定位滚动
                      scrollToMessage(d.groupIndex)
                    }}
                    onMouseEnter={() => {
                      if (dotTimerRef.current) clearTimeout(dotTimerRef.current)
                      setActiveDot(i)
                    }}
                    onMouseLeave={() => {
                      dotTimerRef.current = setTimeout(() => setActiveDot(null), 800)
                    }}
                  >
                    {activeDot === i && (
                      <div
                        className="scroll-nav-tooltip"
                        onClick={() => scrollToMessage(d.groupIndex)}
                        onMouseEnter={() => { if (dotTimerRef.current) clearTimeout(dotTimerRef.current) }}
                        onMouseLeave={() => {
                          dotTimerRef.current = setTimeout(() => setActiveDot(null), 800)
                        }}
                      >{d.firstLine}</div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
          </div>

          {                                     }
          {activeConvId && (
          <footer
            className="input-area"
            onDrop={(e) => {
              e.preventDefault()
              collectImageFiles(e.dataTransfer.files)
            }}
            onDragOver={(e) => e.preventDefault()}
          >
            {pendingImages.length > 0 && (
              <div className="ia-files">
                {pendingImages.map((img, i) => (
                  <span key={i} className="ia-thumb-wrap">
                    <img src={resolveImageSrc(img)} alt="待发送图片" className="ia-thumb" onClick={() => openLightbox(resolveImageSrc(img))} />
                    <button
                      className="ia-thumb-rm"
                      title="移除图片"
                      aria-label={`移除第 ${i + 1} 张图片`}
                      onClick={() => removeImage(i)}
                    >                      <svg width="8" height="8" viewBox="0 0 8 8" aria-hidden="true">
                        <path d="M0 0l8 8M8 0L0 8" stroke="currentColor" strokeWidth="1.4" />
                      </svg>
                    </button>
                  </span>
                ))}
                <span className="ia-files-n">{pendingImages.length} 张图</span>
              </div>
            )}
            {                                          
                                                 
                                                                }
            {                                       
                                                        }
            {(() => {
              const visibleSteers = pendingSteers.filter((s) => s.convId === activeConvId)
              if (visibleSteers.length === 0) return null
              const steersRunning = running || isConversationRunning(activeConvId)
              return (
                <div className="ia-steers">
                  {visibleSteers.map((s) => (
                    <div
                      key={s.id}
                      className={`ia-steer${s.status === 'sent' ? ' sending' : ''}${s.kind === 'queued' ? ' queued' : ''}`}
                    >
                      <button
                        className="ia-steer-main"
                        onClick={() => sendSteerNow(s)}
                        disabled={s.status === 'sent'}
                        title={s.status === 'sent'
                          ? '已送达，将在当前思考/操作结束后注入'
                          : steersRunning
                            ? '点击打断当前轮并立即发送该消息（不点则本轮全部回复结束后自动作为新对话发送）'
                            : '点击立即发送该消息'}
                      >
                        <span className="ia-steer-tag">{s.kind === 'queued' ? '待发' : '引导'}</span>
                        <span className="ia-steer-text">{s.content}</span>
                        <span className="ia-steer-act">
                          {s.status === 'sent'
                            ? '已送达 ✓'
                            : s.kind === 'queued'
                              ? `立即发送${s.images?.length || s.files?.length ? '（含图/附件）' : ''}`
                              : '点击立即生效 ⏎'}
                        </span>
                      </button>
                      <button
                        className="ia-steer-rm"
                        title="删除该条待发引导"
                        aria-label={`删除待发引导 ${s.content}`}
                        onClick={() => removeSteer(s)}
                      >
                        <svg width="8" height="8" viewBox="0 0 8 8" aria-hidden="true">
                          <path d="M0 0l8 8M8 0L0 8" stroke="currentColor" strokeWidth="1.4" />
                        </svg>
                      </button>
                    </div>
                  ))}
                </div>
              )
            })()}
            {pendingFiles.length > 0 && (
              <div className="ia-attach-files">
                {pendingFiles.map((f, i) => (
                  <span key={`${f.path}-${i}`} className="ia-attach-chip">
                    <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" aria-hidden="true">
                      <path d="M8 1v9M4.5 6.5 8 10l3.5-3.5M2.5 13.5h11" />
                    </svg>
                    <span className="ia-attach-name" title={f.path}>{f.name}</span>
                    <button
                      className="ia-attach-rm"
                      title="移除附件"
                      aria-label={`移除附件 ${f.name}`}
                      onClick={() => removeFile(i)}
                    >
                      <svg width="8" height="8" viewBox="0 0 8 8" aria-hidden="true">
                        <path d="M0 0l8 8M8 0L0 8" stroke="currentColor" strokeWidth="1.4" />
                      </svg>
                    </button>
                  </span>
                ))}
              </div>
            )}
            {/* v3.26：输入框外壳——textarea + 底部按钮行同在一个圆角容器内（ChatGPT 式）。
                按钮行与文字区是 flex 兄弟，永不重叠；聚焦时外壳整体高亮 */}
            <div className="ia-shell">
            {/* v3.64：@角色 下拉（绝对定位于外壳上沿；onMouseDown preventDefault 防 blur 关菜单） */}
            {slashOpen && (
              <div className="at-menu skill-menu" role="listbox" aria-label="选择技能">
                {slashFiltered.map((s, i) => (
                  <button
                    key={s.id}
                    type="button"
                    className={`at-menu-item${i === Math.min(slashActive, slashFiltered.length - 1) ? ' active' : ''}`}
                    role="option"
                    aria-selected={i === Math.min(slashActive, slashFiltered.length - 1)}
                    onMouseDown={(e) => e.preventDefault()}
                    onMouseEnter={() => setSlashActive(i)}
                    onClick={() => pickSlashSkill(s)}
                  >
                    <span className="atm-name">{s.name}</span>
                    <span className="atm-hint">{s.trigger}</span>
                  </button>
                ))}
                {slashFiltered.length === 0 && (
                  <div className="at-menu-empty">{slashSkills === null ? '正在加载技能…' : '无匹配技能'}</div>
                )}
              </div>
            )}
            {atOpen && (
              <div className="at-menu" role="listbox" aria-label="选择执行角色">
                {atFiltered.map((r, i) => (
                  <button
                    key={r}
                    type="button"
                    className={`at-menu-item${i === Math.min(atActive, atFiltered.length - 1) ? ' active' : ''}`}
                    role="option"
                    aria-selected={i === Math.min(atActive, atFiltered.length - 1)}
                    onMouseDown={(e) => e.preventDefault()}
                    onMouseEnter={() => setAtActive(i)}                  
                    onClick={() => pickAtRole(r)}
                  >
                    <span className="atm-dot" style={{ background: ROLE_COLOR[r] }} />
                    <span className="atm-name">{roleNames[r] ?? ROLE_LABEL[r]}</span>
                    <span className="atm-hint">@{roleNames[r] ?? ROLE_LABEL[r]}</span>
                  </button>
                ))}
                {atFiltered.length === 0 && <div className="at-menu-empty">无匹配角色</div>}
              </div>
            )}
            <textarea
              ref={taRef}
              value={input}
              onChange={onInputChange}
              onKeyDown={(e) => {
                                                                   
                                                   
                if (slashOpen && !e.nativeEvent.isComposing) {
                  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                    e.preventDefault()
                    if (slashFiltered.length > 0) {
                      setSlashActive((i) => {
                        const n = slashFiltered.length
                        return e.key === 'ArrowDown' ? (i + 1) % n : (i - 1 + n) % n
                      })
                    }
                    return
                  }
                  if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') {
                    if (slashFiltered.length > 0) {
                      e.preventDefault()
                      pickSlashSkill(slashFiltered[Math.min(slashActive, slashFiltered.length - 1)])
                      return
                    }
                  }
                  if (e.key === 'Escape') {
                    e.preventDefault()
                    setSlashOpen(false)
                    return
                  }
                }
                if (atOpen && !e.nativeEvent.isComposing) {
                  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                    e.preventDefault()
                    if (atFiltered.length > 0) {
                      setAtActive((i) => {
                        const n = atFiltered.length
                        return e.key === 'ArrowDown' ? (i + 1) % n : (i - 1 + n) % n
                      })
                    }
                    return
                  }
                  if (e.key === 'Enter' && !e.shiftKey && atFiltered.length > 0) {
                    e.preventDefault()
                    pickAtRole(atFiltered[Math.min(atActive, atFiltered.length - 1)])
                    return
                  }
                  if (e.key === 'Tab' && atFiltered.length > 0) {
                    e.preventDefault()
                    pickAtRole(atFiltered[Math.min(atActive, atFiltered.length - 1)])
                    return
                  }
                }
                if (e.key === 'Escape' && atOpen) {
                  e.preventDefault()
                  setAtOpen(false)
                  return
                }
                                                                                 
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && !e.repeat) {
                  e.preventDefault()
                  onSend()
                }
              }}
              onBlur={() => setTimeout(() => {
                setAtOpen(false)
                setSlashOpen(false)
              }, 150)}
              onPaste={(e) => collectImageFiles(e.clipboardData?.files ?? null)}
              disabled={status !== 'open' || isEvolveRestarting}
              placeholder={status === 'open' ? '输入消息…（Enter 发送，Shift+Enter 换行；可拖拽/粘贴图片）' : '连接中…'}
              rows={2}
              aria-label="消息输入"
            />
            {                                                  }
            <div className="ia-toolbar">
              <div className="iat-left">
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  hidden
                  onChange={onPickAttachments}
                  tabIndex={-1}
                  aria-hidden="true"
                />
                <button
                  className="iat-attach"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={status !== 'open'}
                  title="添加附件（图片 / 文件）"
                  aria-label="添加附件"
                >
                  <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
                    <path d="M8 3v10M3 8h10" />
                  </svg>
                </button>
                <button
                  className="iat-attach"
                  onClick={() => void handleScreenshot()}
                  disabled={status !== 'open'}
                  title={shotTitle}
                  aria-label="截图"
                >
                  <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <rect x="2" y="3.5" width="12" height="9.5" rx="1.5" />
                    <circle cx="8" cy="8.25" r="2.2" />
                    <path d="M5.5 3.5L7 2h2l1.5 1.5" />
                  </svg>
                </button>
              </div>
              <div className="iat-right">
                {                                           }
                {isOptimizeConv && (
                  <div className="evolve-tools">
                    <button
                      className="evolve-restart-btn"
                      onClick={() => void handleOneClickRestart()}
                      disabled={evolveBusy || status !== 'open'}
                      title="一键重启：提交代码快照 → 重新打包 → 打发布版本（保留最近 5 个）→ 重启后端并刷新界面"
                      aria-label="一键重启"
                    >
                      {evolveBusy ? '重启中…' : '一键重启'}
                    </button>
                    <div className="evolve-versions">
                      <button
                        className="evolve-version-btn"
                        onClick={() => void toggleVersions()}
                        disabled={evolveBusy}
                        title="发布版本（最近 5 个），点击恢复"
                        aria-label="发布版本"
                      >
                        版本 ▾
                      </button>
                      {versionOpen && (
                        <div className="evolve-version-menu">
                          {versions.length === 0 ? (
                            <div className="evolve-version-empty">暂无发布版本</div>
                          ) : (
                            versions.map((v) => (
                              <button
                                key={v.tag}
                                className="evolve-version-item"
                                disabled={!!v.is_current || evolveBusy}
                                onClick={() => void handleRestoreVersion(v)}
                                title={`恢复到此版本并重新打包重启`}
                              >
                                <span className="evolve-version-label">{v.label || v.tag}</span>
                                <span className="evolve-version-tag">
                                  {v.tag}
                                  {v.is_current ? '（当前）' : ''}
                                </span>
                              </button>
                            ))
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                )}
                {                                            }
                <button
                  className="opt-btn"
                  onClick={startOptimize}
                  disabled={status !== 'open' || optimizing}
                  title="系统优化：分析当前会话的对话与链路活动，生成分析报告（不跳出当前会话，报告在侧栏「系统优化」查看）"
                  aria-label="系统优化"
                >
                  {optimizing ? (
                    <span className="fold-busy"> 创建中… </span>
                  ) : (
                    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M8 2l1.6 3.6L13.5 7l-3.9 1.4L8 12l-1.6-3.6L2.5 7l3.9-1.4z" />
                    </svg>
                  )}
                </button>
                {                                    }
                <button
                  className="clear-ctx-btn"
                  onClick={() => void handleClearContext()}
                  disabled={status !== 'open' || clearingCtx || running || messages.length === 0}
                  title="清空上下文"
                  aria-label="清空上下文"
                >
                  {clearingCtx ? (
                    <span className="fold-busy"> 清空中… </span>
                  ) : (
                      <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9M13.5 1.5v3h-3" />
                      </svg>
                  )}
                </button>
                {                                               }
                {EXPERIENCE_UI_ENABLED && (
                <button
                  className="fold-btn"
                  onClick={onExperienceReshape}
                  disabled={status !== 'open' || reshaping}
                  title="整理经验包（合并重复、删除冗余；整理前自动备份）"
                  aria-label="整理经验包"
                >
                  {reshaping ? (
                    <span className="fold-busy"> 整理中… </span>
                  ) : (
                    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M2.5 4.5h11M2.5 8h7M2.5 11.5h4" />
                      <path d="M11.5 9.5l1.8 1.8-1.8 1.8" />
                    </svg>
                  )}
                </button>
                )}
                <button
                  className="fold-btn"
                  onClick={onManualFold}
                  disabled={status !== 'open' || folding || messages.length === 0}
                  title="折叠上下文"
                  aria-label="折叠上下文"
                >
                  {folding ? (
                    <span className="fold-busy"> 折叠中… </span>
                  ) : (
                    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M2 4.5h12M2 8h12M2 11.5h12" />
                    </svg>
                  )}
                </button>
                {                                        }
                <button
                  className={`send-btn${running ? ' send-stop' : ''}`}
                  onClick={running ? onStopTurn : onSend}
                  disabled={status !== 'open' || stopping || (!running && !input.trim())}
                  title={running ? '停止当前任务（整轮中断）' : '发送消息'}
                  aria-label={running ? '停止当前任务' : '发送消息'}
                >
                  {running ? (
                    <svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true">
                      <rect x="1" y="1" width="10" height="10" rx="2" fill="currentColor" />
                    </svg>
                  ) : (
                    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M8 13V3M3 8l5-5 5 5" />
                    </svg>
                  )}
                </button>
              </div>
            </div>
            </div>
          </footer>
          )}
        </main>

        <FlowPanel
          onOpenSubtask={setDrawerTask}
          onLocateMessage={locateMessage}
          turnIndex={turnIndex}
        />
      </div>

      {settingsOpen && <SettingsPanel onClose={() => sessionStore.set({ settingsOpen: false })} />}
      {drawerTask && <SubtaskDrawer task={drawerTask} onClose={() => setDrawerTask(null)} />}
      {permission && <PermissionModal permission={permission} onClose={() => dismissPermission(permission.requestId)} />}
      <DialogHost />
      <Lightbox />
    </div>
  )
}

                                      

                                                 

                                        



                                                       

                                                   
                               
                                                                              
