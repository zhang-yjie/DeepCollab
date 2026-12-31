                                          
                                             
                                                         
                                        
import { createStore, useStore } from './createStore'
import { useMemo } from 'react'
import type { AnchorCompletion } from '../types'
import { sanitizeToolLeak } from '../lib/sanitizeToolLeak'
import { stripThinkingBlocks } from '../lib/sanitizeThinking'
import { stripInjectedBlocks } from '../lib/stripInjectedBlocks'
import { stripToolPrefix } from '../lib/toolName'

function cleanContent(text: string): string {
  return stripInjectedBlocks(sanitizeToolLeak(stripThinkingBlocks(text)))
}

export type MsgRole = 'user' | 'main' | 'expert' | 'worker' | 'subtask' | 'inspector' | 'system'

                                           
export interface ToolProgress {
  elapsedS: number
  lastOutputAgoS: number
  lines: number
  warn: string
  warnAgoS: number
}

export interface ToolCallItem {
  id: string                                                       
  name: string
  status: 'running' | 'done' | 'error'
  progress?: ToolProgress
  arguments?: Record<string, unknown>
  message?: string
  result?: { success?: boolean; message?: string; summary?: string }
  ts: number
  durationMs?: number                                                
}

                                     
                                                    
                                                           
export interface FlowSeg {
  kind: 'thinking' | 'text'
  segId?: string                                               
  role?: string                                      
  text: string                                                
  done?: boolean                                      
  ts: number
  durationMs?: number                                                     
}

export interface ChatMessage {
  id: string
  convId: string
  role: MsgRole
  content: string
  optimistic?: boolean
  thinking?: string                                                     
  flow?: FlowSeg[]                                      
  tools?: ToolCallItem[]                                               
  streaming?: boolean                                                    
  card?: 'plan' | 'review' | 'stage' | 'subtask' | 'test' // 卡片类型（迭代 2+ 细分）
                                                                            
                                               
  cardId?: string
                                                                              
                      
  kind?: string
                              
                                                              
  anchorCompletion?: AnchorCompletion
                                                
                                                        
  turnDurationMs?: number
  images?: string[]
  videos?: string[]
  attachments?: { name: string; path: string }[]
  turnKey?: string
  clientId?: string
  draftRow?: boolean
  sendFailed?: boolean
  sentText?: string
  interrupted?: boolean
  ts: number
}

export interface MessagesState {
  byConv: Record<string, ChatMessage[]>                  
}

const empty: Record<string, ChatMessage[]> = {}

export const messagesStore = createStore<MessagesState>({ byConv: empty })

                                                     
                                             
const EMPTY_MSGS: ChatMessage[] = []

                                      
export function useMessages(convId?: string): ChatMessage[] {
  const list = useStore(messagesStore, (s) => (convId ? s.byConv[convId] ?? EMPTY_MSGS : EMPTY_MSGS))
  const raw = useStore(windowStore, (s) => (convId ? s[convId] ?? WINDOW_TAIL : WINDOW_TAIL))
  return useMemo(() => (convId && list.length > 0 ? sliceWindow(list, raw) : list), [convId, list, raw])
}

/** 消息区窗口轮数：始终展示 5 轮（一轮 = 一条用户消息 + 其后的全部输出）。 */
export const TURN_KEEP_LIMIT = 5
const SYNC_MATCH_MS = 10 * 60 * 1000

/** 窗口起始标记：贴尾（跟随最新）。 */
const WINDOW_TAIL = -1

const windowStore = createStore<Record<string, number>>({})

function windowMaxStart(turns: number): number {
  return Math.max(0, turns - TURN_KEEP_LIMIT)
}

/** 按窗口切出可见消息（纯函数）：rawStart=WINDOW_TAIL 表示贴尾 5 轮。 */
function sliceWindow(list: ChatMessage[], rawStart: number): ChatMessage[] {
  const starts = turnUserIndices(list)
  if (starts.length === 0) return list
  const max = windowMaxStart(starts.length)
  const r0 = rawStart === WINDOW_TAIL ? max : Math.max(0, Math.min(rawStart, max))
  const r1 = Math.min(starts.length, r0 + TURN_KEEP_LIMIT)
  const from = starts[r0]
  const to = r1 < starts.length ? starts[r1] : list.length
  return from <= 0 && to >= list.length ? list : list.slice(from, to)
}

/** 窗口起始轮（0-based，已按当前列表夹紧）。 */
function currentWindowStart(convId: string): number {
  const turns = turnUserIndices(messagesStore.get().byConv[convId] ?? []).length
  const max = windowMaxStart(turns)
  const raw = windowStore.get()[convId]
  if (raw == null || raw === WINDOW_TAIL) return max
  return Math.max(0, Math.min(raw, max))
}

function setWindowStart(convId: string, start: number | null): void {
  windowStore.set({ ...windowStore.get(), [convId]: start == null ? WINDOW_TAIL : start })
}

/** 窗口向更早方向平移一轮；已在最早返回 false。 */
export function panWindowOlder(convId: string): boolean {
  const cur = currentWindowStart(convId)
  if (cur <= 0) return false
  setWindowStart(convId, cur - 1)
  return true
}

/** 窗口向更新方向平移一轮；已在尾部返回 false。 */
export function panWindowNewer(convId: string): boolean {
  const turns = turnUserIndices(messagesStore.get().byConv[convId] ?? []).length
  const max = windowMaxStart(turns)
  const cur = currentWindowStart(convId)
  if (cur >= max) return false
  setWindowStart(convId, Math.min(max, cur + 1))
  return true
}

/** 窗口回到最新（贴尾 5 轮）。 */
export function pinWindowToTail(convId: string): void {
  setWindowStart(convId, null)
}

export function isWindowAtTail(convId: string): boolean {
  const turns = turnUserIndices(messagesStore.get().byConv[convId] ?? []).length
  if (turns === 0) return true
  return currentWindowStart(convId) >= windowMaxStart(turns)
}

export function windowStartTurn(convId: string): number {
  return currentWindowStart(convId)
}

/** 窗口内可见消息（非 hook 版本，供测试与调试使用）。 */
export function windowMessages(convId: string): ChatMessage[] {
  const list = messagesStore.get().byConv[convId] ?? []
  if (list.length === 0) return EMPTY_MSGS
  return sliceWindow(list, windowStore.get()[convId] ?? WINDOW_TAIL)
}

/** 窗口是否被定位固定（不再贴尾）。 */
export function isConvAnchored(convId: string): boolean {
  return !isWindowAtTail(convId)
}

export const trimToLatestWindow = pinWindowToTail

export const windowTurnCount = convTurnCount

export const windowFirstNumericId = firstLoadedId

export const windowLastNumericId = lastLoadedId

export function convTurnCount(convId: string): number {
  return turnUserIndices(messagesStore.get().byConv[convId] ?? []).length
}

/** 已加载的最早 / 最新数字消息 id（上下加载的游标）。 */
export function firstLoadedId(convId: string): number | null {
  for (const m of messagesStore.get().byConv[convId] ?? []) {
    const n = numericMsgId(m.id)
    if (n != null) return n
  }
  return null
}

export function lastLoadedId(convId: string): number | null {
  const list = messagesStore.get().byConv[convId] ?? []
  for (let i = list.length - 1; i >= 0; i--) {
    const n = numericMsgId(list[i].id)
    if (n != null) return n
  }
  return null
}

                   

   
                                                     
                                                   
                                             
                                            
   
export function switchConversation(_convId: string) {
                                          
}

                                 
function parseJsonArray<T>(raw: unknown): T[] | undefined {
  if (raw == null) return undefined
  if (Array.isArray(raw)) return raw.length > 0 ? (raw as T[]) : undefined
  try {
    const arr = JSON.parse(String(raw))
    return Array.isArray(arr) && arr.length > 0 ? (arr as T[]) : undefined
  } catch {
    return undefined
  }
}
const DRAFT_SEG_PREFIX = 'draft-'

function isDraftRow(r: Record<string, unknown>): boolean {
  return String(r.msg_type ?? '') === 'draft'
}

function adoptDraftRow(convId: string, r: Record<string, unknown>): ChatMessage {
  const base = rowToChatMessage(convId, r)
  const snapshot = base.thinking ?? ''
  const next: ChatMessage = { ...base, streaming: true }
  delete next.thinking
  if (snapshot) {
    next.flow = [
      { kind: 'thinking', segId: `${DRAFT_SEG_PREFIX}${base.id}`, role: base.role, text: snapshot, ts: base.ts },
    ]
  }
  return next
}

function toChatMessages(
  convId: string,
  rows: Array<Record<string, unknown>>,
  idSet: Set<string>,
  adoptDraft: boolean,
): ChatMessage[] {
  const out: ChatMessage[] = []
  let adopted = false
  for (const r of rows) {
    const id = String(r.id ?? '')
    if (String(r.msg_type ?? '') === 'summary') continue
    if (isDraftRow(r)) {
      if (!adoptDraft || adopted || idSet.has(id)) continue
      adopted = true
      out.push(adoptDraftRow(convId, r))
      continue
    }
    if (idSet.has(id)) continue
    out.push(rowToChatMessage(convId, r))
  }
  return out
}

function adoptSegIndex(flow: FlowSeg[] | undefined, segId: string): number {
  if (!flow || flow.length === 0) return -1
  const last = flow[flow.length - 1]
  if (last.kind !== 'thinking' || last.done) return -1
  const cur = last.segId ?? ''
  if (!cur.startsWith(DRAFT_SEG_PREFIX) || cur === segId) return -1
  return flow.length - 1
}

export function restoreConversationMessages(
  convId: string,
  rows: Array<Record<string, unknown>>,
  opts?: { adoptDraft?: boolean; abortReason?: string },
) {
  const existing = messagesStore.get().byConv[convId] ?? []
  const idSet = new Set(existing.map((m) => m.id))
  const fresh = toChatMessages(convId, rows, idSet, opts?.adoptDraft === true && !takeStreaming(convId, existing))
  writeConvMessages(convId, mergeLoadedMessages(convId, existing, fresh))
  inferSendFailed(convId, opts?.abortReason)
  pinWindowToTail(convId)
}
/** 回拉最新页：未落库的合成行由 mergeLoadedMessages 按 clientId 认领后留在尾部，窗口回到最新。 */
export function restoreLatestWindow(
  convId: string,
  rows: Array<Record<string, unknown>>,
  opts?: { adoptDraft?: boolean },
): void {
  restoreConversationMessages(convId, rows, opts)
  pinWindowToTail(convId)
}

// ===== 消息分页加载（按需加载历史） =====

/** 后端消息行 → 前端 ChatMessage（恢复/分页/定位合并共用映射，自原 restore 逻辑抽取）。 */
function rowToChatMessage(convId: string, r: Record<string, unknown>): ChatMessage {
  const roleRaw = String(r.role ?? '')
  const msgType = String(r.msg_type ?? '')
  let role: MsgRole = 'system'
  if (roleRaw === 'user') role = 'user'
  else if (roleRaw === 'assistant') role = msgType === 'delegate' ? 'expert' : 'main'
  const speaker = String(r.speaker ?? '')
  if (roleRaw === 'assistant' && speaker === 'inspector') role = 'inspector'
  else if (roleRaw === 'assistant' && speaker === 'worker') role = 'worker'
  else if (roleRaw === 'assistant' && speaker === 'expert') role = 'expert'
  else if (roleRaw === 'assistant' && speaker === 'subtask') role = 'subtask'
  else if (roleRaw === 'assistant' && speaker === 'system') role = 'system'
  else if (roleRaw === 'assistant' && speaker === 'main') role = 'main'
  const images = parseJsonArray<string>(r.images)
  const videos = parseJsonArray<string>(r.videos)
  const attachments = parseJsonArray<{ name: string; path: string }>(r.attachments)
  return {
    id: String(r.id ?? ''),
    convId,
    role,
    content: cleanContent(String(r.content ?? '')),
    ts: Number(r.ts) || Date.now(),
    ...(r.client_msg_id ? { clientId: String(r.client_msg_id) } : {}),
    ...(msgType === 'draft' ? { draftRow: true } : {}),
    ...(msgType === 'interrupted' ? { interrupted: true } : {}),
    ...(r.reasoning_content || r.thinking
      ? { thinking: String(r.reasoning_content ?? r.thinking ?? '') }
      : {}),
    ...(r.card ? { card: r.card as ChatMessage['card'] } : {}),
    ...(r.card_id || r.cardId ? { cardId: String(r.card_id ?? r.cardId) } : {}),
    ...(r.kind ? { kind: String(r.kind) } : {}),
    ...(r.turn_duration_ms != null || r.turnDurationMs != null
      ? { turnDurationMs: Number(r.turn_duration_ms ?? r.turnDurationMs) }
      : {}),
    ...(images ? { images } : {}),
    ...(videos ? { videos } : {}),
    ...(attachments ? { attachments } : {}),
  }
}

/** 数据库消息 id（纯数字）→ number；本地合成 id（流式占位/引导等）返回 null。 */
export function numericMsgId(id: string): number | null {
  if (!/^\d+$/.test(id)) return null
  const n = Number(id)
  return Number.isSafeInteger(n) && n > 0 ? n : null
}

// 消息区分页页大小：首屏恢复、向上翻页、定位附近页共用（10 条 ≈ 5 轮）
export const MSG_PAGE_SIZE = 10

interface ConvPagingMeta {
  hasOlder: boolean
  viewportAtBottom: boolean
}

const convPaging = new Map<string, ConvPagingMeta>()

function pagingMeta(convId: string): ConvPagingMeta {
  return convPaging.get(convId) ?? { hasOlder: true, viewportAtBottom: true }
}

export function setViewportAtBottom(convId: string, atBottom: boolean): void {
  if (!convId) return
  const m = pagingMeta(convId)
  m.viewportAtBottom = atBottom
  convPaging.set(convId, m)
}

export function getConvHasMore(convId: string): boolean {
  return pagingMeta(convId).hasOlder
}

export function setConvHasMore(convId: string, hasOlder: boolean): void {
  const m = pagingMeta(convId)
  m.hasOlder = hasOlder
  convPaging.set(convId, m)
}

export function isFollowingLatest(convId: string): boolean {
  return isWindowAtTail(convId)
}

export function setFollowingLatest(convId: string, follow: boolean): void {
  if (follow) pinWindowToTail(convId)
}

/** 全量列表的轮起始索引（一轮 = 一条 user 消息及其后续输出）。 */
function turnUserIndices(list: ChatMessage[]): number[] {
  const out: number[] = []
  for (let i = 0; i < list.length; i++) {
    if (list[i].role === 'user') out.push(i)
  }
  return out
}

/** 行索引所属的轮序号。 */
function turnOfIndex(starts: number[], idx: number): number {
  let turn = 0
  for (let i = 0; i < starts.length; i++) {
    if (starts[i] <= idx) turn = i
    else break
  }
  return turn
}

function writeConvMessages(convId: string, list: ChatMessage[]): void {
  messagesStore.set({ byConv: { ...messagesStore.get().byConv, [convId]: list } })
}

/** 追加 / 替换消息后无需收缩窗口：窗口只由滚动意图平移。 */
function convergeTurnWindow(_convId: string, list: ChatMessage[]): ChatMessage[] {
  return list
}

/** 未定稿的流式空壳行（正文/思考/工具全空）：恢复时丢弃，避免占位残留。 */
function isEmptyShell(m: ChatMessage): boolean {
  return m.id.startsWith('m-')
    && !m.streaming
    && m.content.trim() === ''
    && (m.thinking ?? '').trim() === ''
    && (m.tools ?? []).length === 0
    && (m.flow ?? []).length === 0
}

const contentKey = (m: ChatMessage) => `${m.role} ${m.content.trim()}`

/**
 * 归并后端行与既有行：数字 id 升序去重（fresh 优先，后端更权威）；未落库的合成行
 * （乐观用户消息 / 流式占位）按 clientId 或「角色 + 内容 + 时间接近」认领，未被认领的
 * 合成行锚定在其前驱数字行之后（流式占位排在末轮末尾）。
 */
function mergeLoadedMessages(_convId: string, existing: ChatMessage[], fresh: ChatMessage[]): ChatMessage[] {
  if (fresh.length === 0) return existing
  const seen = new Set<string>()
  const numeric: ChatMessage[] = []
  for (const m of [...fresh, ...existing]) {
    if (numericMsgId(m.id) == null || seen.has(m.id)) continue
    seen.add(m.id)
    numeric.push(m)
  }
  numeric.sort((a, b) => (numericMsgId(a.id) ?? 0) - (numericMsgId(b.id) ?? 0))
  const freshIds = new Set(fresh.map((m) => m.id))
  const freshNumeric = numeric.filter((r) => freshIds.has(r.id))
  const byKey = new Map<string, ChatMessage[]>()
  for (const r of numeric) {
    if (!r.content.trim()) continue
    const arr = byKey.get(contentKey(r)) ?? []
    arr.push(r)
    byKey.set(contentKey(r), arr)
  }
  const consumed = new Set<ChatMessage>()
  const pickClosest = (cands: ChatMessage[], ts: number): ChatMessage | null => {
    let best: ChatMessage | null = null
    let bestGap = Number.POSITIVE_INFINITY
    for (const r of cands) {
      const gap = Math.abs(r.ts - ts)
      if (gap > SYNC_MATCH_MS) continue
      const bestId = best == null ? -1 : (numericMsgId(best.id) ?? 0)
      if (best == null || gap < bestGap || (gap === bestGap && (numericMsgId(r.id) ?? 0) > bestId)) {
        best = r
        bestGap = gap
      }
    }
    return best
  }
  /**
   * 合成行（乐观用户行/流式占位）是否已被后端行覆盖 → 返回覆盖它的数字行 id。
   * 用户消息只认内容全等：另一条更长的同角色消息「以它开头」不代表它已落库，
   * 否则乐观行被吞掉且自身落库行不在窗口内时消息直接消失。
   */
  const matchNumeric = (m: ChatMessage): string | null => {
    if (numericMsgId(m.id) != null) return null
    const cid = m.clientId
    if (cid) {
      const byClient = numeric.find((r) => r.clientId === cid && !consumed.has(r))
      if (byClient) {
        if (m.streaming && byClient.draftRow) return null
        consumed.add(byClient)
        return byClient.id
      }
    }
    if (!m.id.startsWith('u-') && !m.id.startsWith('m-')) return null
    const c = m.content.trim()
    if (!c) return null
    if (m.streaming) {
      const hit = freshNumeric.find((r) => r.role === m.role && r.content.trim() === c && !consumed.has(r))
      if (hit) {
        consumed.add(hit)
        return hit.id
      }
      if (Date.now() - m.ts <= SYNC_MATCH_MS) return null
    }
    const hit = pickClosest((byKey.get(contentKey(m)) ?? []).filter((r) => !consumed.has(r)), m.ts)
    if (hit) {
      consumed.add(hit)
      return hit.id
    }
    if (Date.now() - m.ts > SYNC_MATCH_MS) {
      const stale = (byKey.get(contentKey(m)) ?? []).find((r) => !consumed.has(r))
      if (stale) {
        consumed.add(stale)
        return stale.id
      }
    }
    if (m.role === 'user' || c.length < 12) return null
    const prefixHit = pickClosest(
      numeric.filter((r) => !consumed.has(r) && r.role === m.role && r.content.trim().startsWith(c)),
      m.ts,
    )
    if (prefixHit) {
      consumed.add(prefixHit)
      return prefixHit.id
    }
    return null
  }
  const turnEnd = new Map<string, string>()
  let curTurn: string | null = null
  for (const row of numeric) {
    if (row.role === 'user') curTurn = row.id
    if (curTurn) turnEnd.set(curTurn, row.id)
  }
  const turnOfRow = new Map<string, string>()
  curTurn = null
  for (const row of numeric) {
    if (row.role === 'user') curTurn = row.id
    if (curTurn) turnOfRow.set(row.id, curTurn)
  }
  const anchorKeyOf = (rowId: string): string => {
    const turn = turnOfRow.get(rowId)
    return (turn && turnEnd.get(turn)) || rowId
  }
  const anchored = new Map<string, ChatMessage[]>()
  const headless: ChatMessage[] = []
  let prevId: string | null = null
  for (const m of existing) {
    if (numericMsgId(m.id) != null) {
      prevId = m.id
      continue
    }
    const coveredBy = matchNumeric(m)
    if (coveredBy != null) {
      prevId = coveredBy
      continue
    }
    if (isEmptyShell(m)) continue
    if (prevId == null) headless.push(m)
    else {
      const key = m.streaming ? anchorKeyOf(prevId) : prevId
      const arr = anchored.get(key) ?? []
      arr.push(m)
      anchored.set(key, arr)
      prevId = m.id
    }
  }
  const out: ChatMessage[] = []
  const emitted = new Set<string>()
  for (const m of headless) {
    out.push(m)
    emitted.add(m.id)
  }
  for (const row of numeric) {
    out.push(row)
    emitted.add(row.id)
    let queue = anchored.get(row.id) ?? []
    while (queue.length > 0) {
      const next: ChatMessage[] = []
      for (const m of queue) {
        out.push(m)
        emitted.add(m.id)
        const deeper = anchored.get(m.id)
        if (deeper) next.push(...deeper)
      }
      queue = next
    }
  }
  for (const m of fresh) {
    if (!emitted.has(m.id)) {
      out.push(m)
      emitted.add(m.id)
    }
  }
  return out
}
/** 前插更早的后端行（数字 id 升序去重）；pan 为真时窗口随之向更早方向平移一轮。 */
export function prependOlderMessages(
  convId: string,
  rows: Array<Record<string, unknown>>,
  opts?: { pan?: boolean } | 'shift' | 'fill',
): number {
  if (!convId || rows.length === 0) return 0
  const pan = opts === 'fill' ? false : opts === 'shift' ? true : opts?.pan !== false
  const beforeStart = currentWindowStart(convId)
  const beforeTurns = convTurnCount(convId)
  const existing = messagesStore.get().byConv[convId] ?? []
  const idSet = new Set(existing.map((m) => m.id))
  const fresh = toChatMessages(convId, rows, idSet, false)
  if (fresh.length === 0) return 0
  writeConvMessages(convId, mergeLoadedMessages(convId, existing, fresh))
  const added = convTurnCount(convId) - beforeTurns
  if (added <= 0) return 0
  if (pan) setWindowStart(convId, Math.max(0, beforeStart + added - 1))
  return added
}

/** 向下加载（更新的行）与向上加载共用同一合并路径。 */
export function appendNewerMessages(
  convId: string,
  rows: Array<Record<string, unknown>>,
): number {
  const added = prependOlderMessages(convId, rows, { pan: false })
  if (added > 0) panWindowNewer(convId)
  return added
}
export function mergeAroundMessages(convId: string, rows: Array<Record<string, unknown>>, targetId?: string) {
  if (!convId || rows.length === 0) return
  const existing = messagesStore.get().byConv[convId] ?? []
  const idSet = new Set(existing.map((m) => m.id))
  const fresh = toChatMessages(convId, rows, idSet, false)
  if (fresh.length > 0) writeConvMessages(convId, mergeLoadedMessages(convId, existing, fresh))
  if (!targetId) return
  const list = messagesStore.get().byConv[convId] ?? []
  const idx = list.findIndex((m) => m.id === targetId)
  if (idx < 0) return
  const turn = turnOfIndex(turnUserIndices(list), idx)
  setWindowStart(convId, Math.max(0, turn))
}

export function appendMessage(convId: string, msg: Omit<ChatMessage, 'convId'>) {
  const byConv = messagesStore.get().byConv
  messagesStore.set({ byConv: { ...byConv, [convId]: [...(byConv[convId] ?? []), { ...msg, convId }] } })
}

const ASSISTANT_ROLES: ReadonlySet<MsgRole> = new Set(['main', 'expert', 'worker', 'subtask', 'inspector'])

/**
 * 中途引导（强制模式）消息插入：紧跟「最后一条非 streaming 的 assistant 消息」之后，
 * 而非追加到列表末尾——避免引导沉到后续轮次输出（第二条 main 等）的下方。
 * 点击引导时若模型正在输出（末尾 streaming），引导插到该轮输出之前，
 * 视觉上表现为：前段输出 → 引导 → 后续输出，与后端注入顺序一致。
 */
export function insertSteerMessage(convId: string, msg: Omit<ChatMessage, 'convId'>) {
  const byConv = messagesStore.get().byConv
  const existing = byConv[convId] ?? []
  let at = existing.length
  for (let i = existing.length - 1; i >= 0; i--) {
    const m = existing[i]
    if (ASSISTANT_ROLES.has(m.role) && !m.streaming) {
      at = i + 1
      break
    }
  }
  messagesStore.set({
    byConv: { ...byConv, [convId]: [...existing.slice(0, at), { ...msg, convId }, ...existing.slice(at)] },
  })
}

export function clearConversationMessages(convId: string) {
  const byConv = { ...messagesStore.get().byConv }
  delete byConv[convId]
  convPaging.delete(convId)
  setWindowStart(convId, null)
  messagesStore.set({ byConv })
}
function isEmptyStreamingBody(m: ChatMessage): boolean {
  return (
    m.content.trim() === ''
    && (m.thinking ?? '').trim() === ''
    && (m.tools ?? []).length === 0
    && (m.flow ?? []).every((s) => (s.text ?? '').trim() === '')
  )
}

export function rollbackBusyChat(convId: string, maxAgeMs = 10 * 60 * 1000): string[] {
  if (!convId) return []
  const byConv = messagesStore.get().byConv
  const list = byConv[convId] ?? []
  const now = Date.now()
  const isFreshOptimistic = (m: ChatMessage) =>
    m.role === 'user' && m.optimistic === true && now - m.ts <= maxAgeMs
  const isStaleShell = (m: ChatMessage) =>
    m.streaming && m.id.startsWith('m-') && isEmptyStreamingBody(m)
  const removed: string[] = []
  let k = -1
  for (let i = list.length - 1; i >= 0; i--) {
    if (isFreshOptimistic(list[i])) {
      k = i
      break
    }
  }
  if (k < 0) {
    return removed
  }
  let lo = k
  while (lo > 0 && isFreshOptimistic(list[lo - 1])) lo--
  let hi = k + 1
  while (hi < list.length && isStaleShell(list[hi])) hi++
  for (let i = lo; i <= k; i++) {
    if (list[i].role === 'user') removed.push(list[i].content)
  }
  const kept = [...list.slice(0, lo), ...list.slice(hi)]
  messagesStore.set({ byConv: { ...byConv, [convId]: kept } })
  return removed
}

function msgHasAssistantOutput(m: ChatMessage): boolean {
  if (!ASSISTANT_ROLES.has(m.role) || m.card) return false
  return (
    m.content.trim() !== ''
    || (m.thinking ?? '').trim() !== ''
    || (m.tools ?? []).length > 0
    || (m.flow ?? []).some((s) => (s.text ?? '').trim() !== '')
  )
}

function emptyStreamingTail(list: ChatMessage[], from: number): number {
  let hi = from
  while (hi < list.length && list[hi].streaming && isEmptyStreamingBody(list[hi])) hi++
  return hi
}

/**
 * 加载态推断失败：最后一条用户消息之后只有 interrupted 提示（该轮无正常产出）→ 标 sendFailed。
 * abortReason 为 'user'（用户手动停止）同样可撤回——该轮可能连助手消息都没有（停止时尚未产出）。
 */
export function inferSendFailed(convId: string, abortReason?: string): void {
  if (!convId) return
  const byConv = messagesStore.get().byConv
  const list = byConv[convId] ?? []
  if (list.length === 0) return
  let idx = -1
  for (let i = list.length - 1; i >= 0; i--) {
    if (list[i].role === 'user') {
      idx = i
      break
    }
  }
  if (idx < 0 || list[idx].sendFailed) return
  const after = list.slice(idx + 1)
  if (after.some((m) => !m.interrupted && msgHasAssistantOutput(m))) return
  if (!after.some((m) => m.interrupted) && abortReason !== 'user') return
  messagesStore.set({
    byConv: { ...byConv, [convId]: list.map((m, i) => (i === idx ? { ...m, sendFailed: true } : m)) },
  })
}

/** 发送失败标记：给指定（缺省最后一条）用户消息标 failed，并清掉其后的空流式占位。 */
export function markSendFailed(convId: string, clientMsgId?: string): void {
  if (!convId) return
  const byConv = messagesStore.get().byConv
  const list = byConv[convId] ?? []
  let idx = -1
  if (clientMsgId) {
    idx = list.findIndex((m) => m.role === 'user' && (m.id === clientMsgId || m.clientId === clientMsgId))
  } else {
    for (let i = list.length - 1; i >= 0; i--) {
      if (list[i].role === 'user') { idx = i; break }
    }
  }
  if (idx < 0) return
  const userMsg = list[idx]
  if (list.slice(idx + 1).some((m) => !m.interrupted && msgHasAssistantOutput(m))) return
  const hi = emptyStreamingTail(list, idx + 1)
  const next = [...list.slice(0, idx), { ...userMsg, sendFailed: true }, ...list.slice(hi)]
  messagesStore.set({ byConv: { ...byConv, [convId]: next } })
}

/** 该轮已有正常产出（或成功开始）→ 清掉失败标记。 */
export function clearSendFailed(convId: string): void {
  if (!convId) return
  const byConv = messagesStore.get().byConv
  const list = byConv[convId] ?? []
  let idx = -1
  for (let i = list.length - 1; i >= 0; i--) {
    if (list[i].role === 'user') { idx = i; break }
  }
  if (idx < 0 || !list[idx].sendFailed) return
  messagesStore.set({
    byConv: { ...byConv, [convId]: list.map((m, i) => (i === idx ? { ...m, sendFailed: false } : m)) },
  })
}

/**
 * 用户手动停止（abort_reason='user'）：把被中断那一轮的用户消息标失败（显示撤回/重发），
 * 其后的助手消息标 interrupted（撤回时一并删除，与库里 msg_type='interrupted' 对齐）。
 * 中断归属「最后一条流式消息」所在轮：待发条目立即发送时末尾已追加新用户消息，不能错标它。
 */
export function markStoppedTurn(convId: string): void {
  if (!convId) return
  const byConv = messagesStore.get().byConv
  const list = byConv[convId] ?? []
  if (list.length === 0) return
  let sIdx = -1
  for (let i = list.length - 1; i >= 0; i--) {
    if (list[i].streaming) { sIdx = i; break }
  }
  let idx = -1
  for (let i = (sIdx >= 0 ? sIdx : list.length) - 1; i >= 0; i--) {
    if (list[i].role === 'user') { idx = i; break }
  }
  if (idx < 0) return
  const hi = sIdx >= 0 ? sIdx : list.length - 1
  if (list.slice(idx + 1).some((m) => !m.streaming && !m.interrupted && msgHasAssistantOutput(m))) return
  messagesStore.set({
    byConv: {
      ...byConv,
      [convId]: list.map((m, i) => {
        if (i === idx) return { ...m, sendFailed: true }
        if (i > idx && i <= hi && ASSISTANT_ROLES.has(m.role) && !m.card) return { ...m, interrupted: true }
        return m
      }),
    },
  })
}

/** 撤回/重发：移除失败的用户消息及其后的空流式占位与 interrupted 提示。 */
export function removeFailedMessage(convId: string, msgId: string): void {
  const byConv = messagesStore.get().byConv
  const list = byConv[convId] ?? []
  const idx = list.findIndex((m) => m.id === msgId)
  if (idx < 0) return
  let hi = idx + 1
  while (hi < list.length && (list[hi].interrupted || (list[hi].streaming && isEmptyStreamingBody(list[hi])))) hi++
  messagesStore.set({ byConv: { ...byConv, [convId]: [...list.slice(0, idx), ...list.slice(hi)] } })
  inferSendFailed(convId)
}

/** 发送失败收尾：定稿/移除空流式占位后，给该轮最后一条用户消息标失败。 */
export function finalizeFailedTurn(convId: string): void {
  finalizeStreamingForConfirm(convId)
  markSendFailed(convId)
}

function appendSystem(prefix: string, content: string, convId: string, kind?: string) {
  if (!content || !convId) return
  appendMessage(convId, {
    id: `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    role: 'system',
    content,
    kind,
    ts: Date.now(),
  })
}

                                                    
                                                                      
                                             
export function appendCardMessage(
  convId: string,
  card: NonNullable<ChatMessage['card']>,
  cardId: string,
  content: string,
  role: MsgRole = 'system',
) {
  if (!convId) return
  appendMessage(convId, {
    id: `card-${card}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    role,
    content,
    card,
    cardId,
    ts: Date.now(),
  })
}

                                        
                                                 
                  

                                                                
export function newLocalMsgId(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}

function newStreamingMsgId() {
  return newLocalMsgId('m')
}

   
                                          
                                                              
                         
   
function lastStreamingMsg(msgs: ChatMessage[]): ChatMessage | undefined {
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (msgs[i].streaming) return msgs[i]
  }
  return undefined
}

function takeStreaming(_convId: string, msgs: ChatMessage[]): ChatMessage | undefined {
  return lastStreamingMsg(msgs)
}
function applyStreamingUpdate(convId: string, existing: ChatMessage[], streamingMsg: ChatMessage, next: ChatMessage): void {
  const idx = existing.findIndex((m) => m.id === streamingMsg.id)
  if (idx < 0) {
    messagesStore.set({ byConv: { ...messagesStore.get().byConv, [convId]: [...existing, next] } })
    return
  }
  const byConv = messagesStore.get().byConv
  messagesStore.set({
    byConv: { ...byConv, [convId]: [...existing.slice(0, idx), next, ...existing.slice(idx + 1)] },
  })
}

function removeStreamingRow(convId: string, existing: ChatMessage[], streamingMsg: ChatMessage): void {
  const idx = existing.findIndex((m) => m.id === streamingMsg.id)
  if (idx < 0) return
  const byConv = messagesStore.get().byConv
  messagesStore.set({
    byConv: { ...byConv, [convId]: [...existing.slice(0, idx), ...existing.slice(idx + 1)] },
  })
}

                                                                
                                                   
                                          
function isRoleKey(r?: string): r is MsgRole {
  return r === 'main' || r === 'expert' || r === 'worker' || r === 'subtask' || r === 'inspector'
}

   
                                      
                                                          
                                                     
                                                    
                                                           
                                                             
   
export function startStreamingMessage(convId: string, ev?: { seg_id?: string; role?: string }): string | undefined {
  if (!convId) return undefined
  clearSendFailed(convId)
  flushReasoningBuffer()
  const byConv = messagesStore.get().byConv
  const existing = byConv[convId] ?? []
  const streamingMsg = takeStreaming(convId, existing)
                                                          
                                                       
  const placeholderRole: MsgRole = isRoleKey(ev?.role) ? ev.role : 'main'
  if (!streamingMsg) {
    toolLeakStopped.delete(convId)
    const newId = newStreamingMsgId()
    messagesStore.set({
      byConv: {
        ...byConv,
        [convId]: convergeTurnWindow(convId, [
          ...existing,
          {
            id: newId,
            clientId: newId,
            convId,
            role: placeholderRole,
            content: '',
            streaming: true,
            ts: Date.now(),
            ...(ev?.seg_id ? { flow: [newThinkingSeg(ev.seg_id, ev.role)] } : {}),
          },
        ]),
      },
    })
    return newId
  }
                                                           
  // v3.9x：发送时预建占位为 main（无 role），reasoning_start 带 role 到达后校准为实际发言角色
  // ——修复「其他角色思考中显示大哥，done 后才变角色」（role_runner 的 reasoning_start 携带 role）。
  const nextRole: MsgRole = isRoleKey(ev?.role) ? ev.role : streamingMsg.role
  const roleChanged = nextRole !== streamingMsg.role
  const incomingSegId = ev?.seg_id
  if (incomingSegId && !(streamingMsg.flow ?? []).some((s) => s.kind === 'thinking' && s.segId === incomingSegId)) {
    const takeOver = adoptSegIndex(streamingMsg.flow, incomingSegId)
    applyStreamingUpdate(convId, existing, streamingMsg, {
      ...streamingMsg,
      ...(roleChanged ? { role: nextRole } : {}),
      flow:
        takeOver >= 0
          ? (streamingMsg.flow ?? []).map((s, i) => (i === takeOver ? { ...s, segId: incomingSegId } : s))
          : [...(streamingMsg.flow ?? []), newThinkingSeg(incomingSegId, ev.role)],
    })
    return streamingMsg.id
  }
  if (roleChanged) {
    applyStreamingUpdate(convId, existing, streamingMsg, { ...streamingMsg, role: nextRole })
  }
  return streamingMsg.id
}

                                       
function newThinkingSeg(segId: string, role?: string): FlowSeg {
  return { kind: 'thinking', segId, role: role || 'main', text: '', ts: Date.now() }
}

                                                            
                                                         
                                                
                                                     
                                                             
                   
type ReasoningPending = { convId: string; segId?: string; delta: string }
const reasoningPending = new Map<string, ReasoningPending>()
const toolLeakStopped = new Set<string>()
let reasoningRafId: number | null = null

function scheduleReasoningFlush() {
  if (reasoningRafId == null) {
    reasoningRafId = requestAnimationFrame(() => {
      reasoningRafId = null
      flushReasoningBuffer()
    })
  }
}

                                          
export function flushReasoningBuffer() {
  if (reasoningRafId != null) {
    cancelAnimationFrame(reasoningRafId)
    reasoningRafId = null
  }
  if (reasoningPending.size === 0) return
  const batch = Array.from(reasoningPending.values())
  reasoningPending.clear()
  for (const p of batch) applyReasoningDelta(p.convId, p.delta, p.segId)
}

                                                             
function applyReasoningDelta(convId: string, delta: string, segId?: string) {
  if (!convId) return
  const byConv = messagesStore.get().byConv
  const existing = byConv[convId] ?? []
  const streamingMsg = takeStreaming(convId, existing)
  if (!streamingMsg) {
                                                      
    const msg: ChatMessage = {
      id: newStreamingMsgId(),
      convId,
      role: 'main',
      content: '',
      ...(segId
        ? { flow: [{ kind: 'thinking' as const, segId, role: 'main', text: delta, ts: Date.now() }] }
        : { thinking: delta }),
      streaming: true,
      ts: Date.now(),
    }
    messagesStore.set({ byConv: { ...byConv, [convId]: convergeTurnWindow(convId, [...existing, msg]) } })
    return
  }
  if (segId) {
                                                    
    const flow = streamingMsg.flow ?? []
    const segIdx = flow.findIndex((s) => s.kind === 'thinking' && s.segId === segId)
    const takeOver = segIdx >= 0 ? -1 : adoptSegIndex(flow, segId)
    const nextFlow =
      segIdx >= 0
        ? flow.map((s, i) => (i === segIdx ? { ...s, text: s.text + delta } : s))
        : takeOver >= 0
          ? flow.map((s, i) => (i === takeOver ? { ...s, segId, text: s.text + delta } : s))
          : [...flow, { kind: 'thinking' as const, segId, role: 'main', text: delta, ts: Date.now() }]
    applyStreamingUpdate(convId, existing, streamingMsg, { ...streamingMsg, flow: nextFlow })
    return
  }
  applyStreamingUpdate(convId, existing, streamingMsg, {
    ...streamingMsg,
    thinking: (streamingMsg.thinking ?? '') + delta,
  })
}

   
                                                                
                                                 
                                                     
                             
                                                                  
                                             
   
export function streamingEventToStore(ev: { type: string; delta?: string; seg_id?: string; conversation_id?: string }) {
  const convId = (ev.conversation_id ?? '') || ''
  if (!convId) return
  clearSendFailed(convId)
                                                            
                                                     
  if (ev.type === 'reasoning') {
    const delta = ev.delta ?? ''
    if (typeof requestAnimationFrame !== 'function') {
      applyReasoningDelta(convId, delta, ev.seg_id)
      return
    }
    const key = `${convId}\u0000${ev.seg_id ?? ''}`
    const cur = reasoningPending.get(key)
    reasoningPending.set(key, { convId, segId: ev.seg_id, delta: (cur?.delta ?? '') + delta })
    scheduleReasoningFlush()
    return
  }
  flushReasoningBuffer()
  const byConv = messagesStore.get().byConv
  const existing = byConv[convId] ?? []
  const streamingMsg = takeStreaming(convId, existing)
  if (toolLeakStopped.has(convId)) return
  const rawDelta = ev.delta ?? ''
  const prevLen = streamingMsg?.content.length ?? 0
  const toolSafe = sanitizeToolLeak((streamingMsg?.content ?? '') + rawDelta)
  const safeContent = stripInjectedBlocks(toolSafe)
  const safeDelta = safeContent.slice(prevLen)
  if (toolSafe.length < prevLen + rawDelta.length) {
    toolLeakStopped.add(convId)
  }
  if (!streamingMsg) {
                                           
    const msg: ChatMessage = {
      id: newStreamingMsgId(),
      convId,
      role: 'main',
      content: cleanContent(rawDelta),
      streaming: true,
      ts: Date.now(),
    }
    messagesStore.set({ byConv: { ...byConv, [convId]: convergeTurnWindow(convId, [...existing, msg]) } })
    return
  }
                                                          
  const flow = streamingMsg.flow
  if (flow && flow.length > 0) {
    const last = flow[flow.length - 1]
    if (last.kind === 'text') {
      const nextFlow = [...flow.slice(0, -1), { ...last, text: last.text + safeDelta }]
      applyStreamingUpdate(convId, existing, streamingMsg, {
        ...streamingMsg,
        content: safeContent,
        flow: nextFlow,
      })
      return
    }
                                     
    const closed = last.kind === 'thinking' && !last.done ? [...flow.slice(0, -1), { ...last, done: true }] : flow
    applyStreamingUpdate(convId, existing, streamingMsg, {
      ...streamingMsg,
      content: safeContent,
      flow: [...closed, { kind: 'text' as const, text: safeDelta, ts: Date.now() }],
    })
    return
  }
  applyStreamingUpdate(convId, existing, streamingMsg, { ...streamingMsg, content: safeContent })
}

   
                                                          
                                        
   
export function endThinkingSeg(convId: string, segId?: string) {
  if (!convId) return
  flushReasoningBuffer()
  const existing = messagesStore.get().byConv[convId] ?? []
  const streamingMsg = takeStreaming(convId, existing)
  if (!streamingMsg || !streamingMsg.flow || streamingMsg.flow.length === 0) return
  const flow = streamingMsg.flow
  let target = -1
  if (segId) {
    target = flow.findIndex((s) => s.kind === 'thinking' && s.segId === segId && !s.done)
    if (target < 0) target = adoptSegIndex(flow, segId)
  } else {
    for (let i = flow.length - 1; i >= 0; i--) {
      if (flow[i].kind === 'thinking' && !flow[i].done) { target = i; break }
    }
  }
  if (target < 0) return
  const now = Date.now()
  applyStreamingUpdate(convId, existing, streamingMsg, {
    ...streamingMsg,
    flow: flow.map((s, i) =>
      i === target ? { ...s, ...(segId ? { segId } : {}), done: true, durationMs: Math.max(0, now - s.ts) } : s,
    ),
  })
}

                                                  
                                                  
                                         
                                                          
/** done 定稿：最终 content 比流式 text 段多出的尾部（如流中断提示）并回最后一个 text 段，避免 flow 渲染挡住 content 尾部。 */
function foldContentTailIntoFlow(flow: FlowSeg[], content: string): FlowSeg[] {
  let lastIdx = -1
  let flowText = ''
  for (let i = 0; i < flow.length; i++) {
    if (flow[i].kind !== 'text') continue
    lastIdx = i
    flowText += flow[i].text
  }
  if (lastIdx < 0 || flowText.trim() === '') return flow
  if (!content.startsWith(flowText) || content.length <= flowText.length) return flow
  const tail = content.slice(flowText.length)
  return flow.map((s, i) => (i === lastIdx ? { ...s, text: s.text + tail } : s))
}

export function doneEventToStore(ev: {
  type: string
  content?: string
  conversation_id?: string
  speaker?: string
  anchor_completion?: AnchorCompletion
  turn_duration_ms?: number
  images?: string[]
  videos?: string[]
  msg_id?: number
  interrupted?: boolean
}) {
  const convId = (ev.conversation_id ?? '') || ''
  if (!convId) return
  toolLeakStopped.delete(convId)
  clearSendFailed(convId)
  flushReasoningBuffer()
  const byConv = messagesStore.get().byConv
  const existing = byConv[convId] ?? []
                                                     
  const streamingMsg = takeStreaming(convId, existing)
                                                   
                                                         
                     
  const isSystem = ev.speaker === 'system'
  const speakerRole: MsgRole = isSystem
    ? 'system'
    : ev.speaker && isRoleKey(ev.speaker)
      ? ev.speaker
      : (streamingMsg?.role ?? 'main')
  const dbId =
    ev.speaker !== 'system' && ev.msg_id != null && Number.isFinite(Number(ev.msg_id)) && Number(ev.msg_id) > 0
      ? String(Number(ev.msg_id))
      : ''
  if (dbId && existing.some((m) => m.id === dbId)) {
    if (streamingMsg) removeStreamingRow(convId, existing, streamingMsg)
    const cur = messagesStore.get().byConv[convId] ?? existing
    const i = cur.findIndex((m) => m.id === dbId)
    if (i >= 0) {
      const doneContent = ev.content && ev.content.trim() ? cleanContent(ev.content) : ''
      const next: ChatMessage = {
        ...cur[i],
        ...(streamingMsg?.flow
          ? { flow: foldContentTailIntoFlow(streamingMsg.flow, doneContent || cur[i].content) }
          : {}),
        ...(streamingMsg?.tools ? { tools: streamingMsg.tools } : {}),
        ...(streamingMsg?.thinking ? { thinking: streamingMsg.thinking } : {}),
        ...(ev.content && ev.content.trim() ? { content: cleanContent(ev.content) } : {}),
        ...(ev.anchor_completion ? { anchorCompletion: ev.anchor_completion } : {}),
        ...(ev.turn_duration_ms != null ? { turnDurationMs: ev.turn_duration_ms } : {}),
        ...(ev.images && ev.images.length > 0 ? { images: ev.images } : {}),
        ...(ev.videos && ev.videos.length > 0 ? { videos: ev.videos } : {}),
        ...(ev.interrupted ? { interrupted: true } : {}),
      }
      delete next.streaming
      messagesStore.set({
        byConv: {
          ...messagesStore.get().byConv,
          [convId]: [...cur.slice(0, i), next, ...cur.slice(i + 1)],
        },
      })
    }
    if (ev.interrupted) markSendFailed(convId)
    return
  }
  if (streamingMsg && isSystem) {
    const hasBody =
      streamingMsg.content.trim() !== '' ||
      (streamingMsg.thinking ?? '').trim() !== '' ||
      (streamingMsg.tools ?? []).length > 0 ||
      (streamingMsg.flow ?? []).some((s) => (s.text ?? '').trim() !== '')
    const notice = ev.content && ev.content.trim()
      ? {
          id: `sys-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          convId,
          role: 'system' as MsgRole,
          content: cleanContent(ev.content),
          ts: Date.now(),
        }
      : null
    if (hasBody) {
      const idx = existing.findIndex((m) => m.id === streamingMsg.id)
      const finalized = { ...streamingMsg, streaming: false }
      const next = idx < 0
        ? [...existing, finalized]
        : [...existing.slice(0, idx), finalized, ...existing.slice(idx + 1)]
      messagesStore.set({
        byConv: { ...byConv, [convId]: notice ? [...next, notice] : next },
      })
    } else if (notice) {
      applyStreamingUpdate(convId, existing, streamingMsg, {
        ...streamingMsg,
        role: 'system',
        content: notice.content,
        streaming: false,
        anchorCompletion: ev.anchor_completion,
      })
    } else {
      removeStreamingRow(convId, existing, streamingMsg)
    }
    return
  }
  if (streamingMsg) {
    const finalContent = ev.content && ev.content.trim() ? cleanContent(ev.content) : streamingMsg.content
    applyStreamingUpdate(convId, existing, streamingMsg, {
      ...streamingMsg,
                                                                    
                                            
      ...(dbId ? { id: dbId } : {}),
      role: speakerRole,
      content: finalContent,
      ...(streamingMsg.flow ? { flow: foldContentTailIntoFlow(streamingMsg.flow, finalContent) } : {}),
      streaming: false,
      anchorCompletion: ev.anchor_completion,
      ...(ev.turn_duration_ms != null ? { turnDurationMs: ev.turn_duration_ms } : {}),
      ...(ev.images && ev.images.length > 0 ? { images: ev.images } : {}),
      ...(ev.videos && ev.videos.length > 0 ? { videos: ev.videos } : {}),
      ...(ev.interrupted ? { interrupted: true } : {}),
    })
  } else if (ev.content) {
    messagesStore.set({
      byConv: {
        ...byConv,
        [convId]: convergeTurnWindow(convId, [
          ...existing,
          {
            id: dbId || newLocalMsgId('done'),
            convId,
            role: speakerRole,
            content: cleanContent(ev.content),
            anchorCompletion: ev.anchor_completion,
            ...(ev.turn_duration_ms != null ? { turnDurationMs: ev.turn_duration_ms } : {}),
            ...(ev.images && ev.images.length > 0 ? { images: ev.images } : {}),
            ...(ev.videos && ev.videos.length > 0 ? { videos: ev.videos } : {}),
            ...(ev.interrupted ? { interrupted: true } : {}),
            ts: Date.now(),
          },
        ]),
      },
    })
  }
  if (ev.interrupted) markSendFailed(convId)
}

/**
 * v3.33：确认卡到达 → 定稿当前流式消息（仅清 streaming 标志，保留内容）。
 * 后端 gate turn（requirement/plan/test_loop_exceeded）不发 done，此前
 * streaming 占位永真 → 界面卡「思考中」。配合 App.tsx 收到 plan_confirm_request
 * 时复位 running，恢复"等待用户决策"的正常 UI。
 */
export function finalizeStreamingForConfirm(convId: string) {
  if (!convId) return
  flushReasoningBuffer()
  const existing = messagesStore.get().byConv[convId] ?? []
  const streamingMsg = takeStreaming(convId, existing)
  if (!streamingMsg) return
  const hasContent =
    streamingMsg.content.trim() !== '' ||
    (streamingMsg.thinking ?? '').trim() !== '' ||
    (streamingMsg.tools ?? []).length > 0 ||
    (streamingMsg.flow ?? []).some((s) => (s.text ?? '').trim() !== '')
  if (!hasContent) {
    // 大哥本轮仅思考/仅调工具（无正文输出）→ 移除空占位，避免出现"大哥下面啥也没有"的空气泡
    removeStreamingRow(convId, existing, streamingMsg)
    return
  }
  applyStreamingUpdate(convId, existing, streamingMsg, { ...streamingMsg, streaming: false })
}

/**
 * v3.27：tool_event → 挂到会话最后一条流式 main 消息的 tools 列表
 *（codex 风格：工具调用展示在思考块之后、正文之前）。upsert by tool_call_id：
 * running 先到建条目，done/error 原位更新状态与结果。
 * v3.46.2：无流式消息时**自动创建占位**（原静默忽略）——模型不输出 reasoning
 * 直接调工具时（无 reasoning_start/token 事件）此前工具调用全部丢失，协作面板
 * 「工具调用记录」为空（实测"查天气"web_fetch 丢失）。
 */
export function toolEventToStore(ev: {
  type: string
  name?: string
  status?: string
  tool_call_id?: string
  arguments?: Record<string, unknown>
  message?: string
  result?: { success?: boolean; message?: string; summary?: string }
  conversation_id?: string
}) {
  const convId = (ev.conversation_id ?? '') || ''
  if (!convId || ev.type !== 'tool_event') return
  clearSendFailed(convId)
  flushReasoningBuffer()
  const existing = messagesStore.get().byConv[convId] ?? []
  let streamingMsg = takeStreaming(convId, existing)
  if (!streamingMsg) {
    // v3.46.2：无流式消息（模型未思考直接调工具）→ 创建占位再挂工具
    startStreamingMessage(convId)
    const fresh = messagesStore.get().byConv[convId] ?? []
    streamingMsg = lastStreamingMsg(fresh)
    if (!streamingMsg) return
  }
  const key =
    ev.tool_call_id ||
    `${ev.name ?? 'tool'}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`
  const item: ToolCallItem = {
    id: key,
    name: stripToolPrefix(ev.name ?? 'tool'),
    status: (ev.status as ToolCallItem['status']) ?? 'running',
    arguments: ev.arguments,
    message: ev.message,
    result: ev.result,
    ts: Date.now(),
  }
  const cur = streamingMsg.tools ?? []
  const idx = cur.findIndex((t) => t.id === key)
  const merged: ToolCallItem =
    idx >= 0 && !item.arguments && cur[idx].arguments
      ? { ...item, arguments: cur[idx].arguments }
      : item
  // v3.67：结束态补耗时（running→done/error，前端事件到达时差）
  const finished = merged.status !== 'running'
  const finalItem = finished && idx >= 0 ? { ...merged, durationMs: Math.max(0, Date.now() - cur[idx].ts) } : merged
  const nextTools = idx >= 0 ? cur.map((t, i) => (i === idx ? finalItem : t)) : [...cur, item]
  const existingNow = messagesStore.get().byConv[convId] ?? []
  applyStreamingUpdate(convId, existingNow, streamingMsg, { ...streamingMsg, tools: nextTools })
}

export function toolProgressToStore(ev: {
  type: string
  conversation_id?: string
  tool_call_id?: string
  elapsed_s?: number
  last_output_ago_s?: number
  lines?: number
  warn?: string
  warn_ago_s?: number
}) {
  if (ev.type !== 'tool_progress') return
  const convId = ev.conversation_id ?? ''
  if (!convId) return
  const existing = messagesStore.get().byConv[convId] ?? []
  const streamingMsg = lastStreamingMsg(existing)
  if (!streamingMsg) return
  const cur = streamingMsg.tools ?? []
  const key = ev.tool_call_id ?? ''
  let idx = key ? cur.findIndex((t) => t.id === key) : -1
  if (idx < 0) {
    for (let i = cur.length - 1; i >= 0; i--) {
      if (cur[i].status === 'running') {
        idx = i
        break
      }
    }
  }
  if (idx < 0 || cur[idx].status !== 'running') return
  const progress: ToolProgress = {
    elapsedS: Number(ev.elapsed_s ?? 0),
    lastOutputAgoS: Number(ev.last_output_ago_s ?? 0),
    lines: Number(ev.lines ?? 0),
    warn: ev.warn ?? '',
    warnAgoS: Number(ev.warn_ago_s ?? 0),
  }
  const nextTools = cur.map((t, i) => (i === idx ? { ...t, progress } : t))
  applyStreamingUpdate(convId, existing, streamingMsg, { ...streamingMsg, tools: nextTools })
}

/** 一次性提示类事件（error/busy/explore_unsupported/test_list_emitted/manual_fold_result/cost_notice/advice）→ system 消息。 */
export function noticeEventToStore(ev: {
  type: string
  content?: string
  message?: string
  conversation_id?: string
  test_list?: { name: string; command: string }[]
  verdict?: string
  summary?: string | null
  folded?: number
  reason?: string | null
  success?: boolean
  written?: number
  removed?: number
  merged?: number
  backed_up?: string
  source?: 'llm' | 'fallback'
  confirmType?: string
  decision?: string
}) {
  const convId = (ev.conversation_id ?? '') || ''
  switch (ev.type) {
    case 'assistant_message':
      // v3.41（步骤 B）：确认内容聊天化——gate 确认点内容以 assistant 消息展示（非卡片）
      // 2026-08-10：多角色场景（头脑风暴/指定角色发言）事件带 speaker → 按角色显示
      if (ev.content && convId) {
        const sp = String((ev as { speaker?: string }).speaker ?? '')
        const role: MsgRole =
          sp === 'inspector' ? 'inspector'
          : sp === 'worker' ? 'worker'
          : sp === 'expert' ? 'expert'
          : sp === 'subtask' ? 'subtask'
          : 'main'
        appendMessage(convId, {
          id: `confirm-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          role,
          content: ev.content,
          kind: 'confirm',
          ts: Date.now(),
        })
      }
      break
    case 'plan_confirm_request':
      // 确认聊天化（与 assistant_message 同语义）：plan_confirm_request 不再靠
      // 独立卡片渲染——把确认文案作为 main 角色聊天气泡展示，gate 拦截由
      // pipelineEventToStore 的 confirm 控制位承担（不变）。测试超限带 decision
      // 时把后端决策说明并入文案前端，用户可见。
      if (ev.message && convId) {
        const prefix = ev.decision === 'test_loop_exceeded'
          ? '⚙️ 机械测试循环超限：\n'
          : ''
        appendMessage(convId, {
          id: `confirm-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          role: 'main',
          content: prefix + ev.message,
          kind: 'confirm',
          ts: Date.now(),
        })
      }
      break
    case 'error':
      if (ev.content) appendSystem('err', ev.content, convId, 'error')
      break
    case 'busy':
      if (ev.message) appendSystem('busy', ev.message, convId, 'busy')
      break
    case 'explore_unsupported':
      if (ev.message) appendSystem('explore', ev.message, convId, 'explore')
      break
    case 'test_list_emitted':
      if (ev.test_list && ev.test_list.length > 0) {
        appendSystem('tlist', `已产出 test_list（${ev.test_list.length} 条，执行前 emit）`, convId, 'tlist')
      }
      break
    case 'manual_fold_result':
      // v3.19（迭代 11 §4.5）：手动折叠结果——成功展示摘要 system 消息，失败提示原因
      if (ev.summary) {
        appendSystem('fold', `已深度重置上下文（折叠 ${ev.folded ?? 0} 条旧内容）\n\n${ev.summary}`, convId, 'fold')
      } else if (ev.reason) {
        appendSystem('fold', `折叠未执行：${ev.reason}`, convId, 'fold')
      }
      break
    case 'experience_reshape_result':
      if (ev.success) {
        const backup = ev.backed_up ? `，备份在 ${ev.backed_up}` : ''
        appendSystem(
          'exp',
          `经验包已整理：改写 ${ev.written ?? 0} 条、合并候选 ${ev.merged ?? 0} 条、删除冗余 ${ev.removed ?? 0} 条${backup}`,
          convId,
          'fold',
        )
      } else if (ev.reason) {
        appendSystem('exp', `经验包未整理：${ev.reason}`, convId, 'fold')
      }
      break
    case 'cost_notice':
    case 'cost_warning':
      // 预算 60%/75% 提示已改为右侧面板「上下文/成本」占比条常驻展示（不再插入聊天流）
      break
    case 'advice':
      // 迭代 19（详细设计 08 §2.8）：高风险任务建议（LLM 主动 / 系统兜底）
      if (ev.message) {
        appendSystem('advice', `${ev.source === 'fallback' ? '系统提示：' : ''}${ev.message}`, convId, 'advice')
      }
      break
    default:
      break
  }
}
