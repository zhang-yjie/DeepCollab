import { createStore, useStore } from './createStore'

export interface SideChatTurn {
  id: string
  question: string
  answer: string
  reasoning: string
  status: 'running' | 'done' | 'error' | 'stopped'
  error: string
  role: string
  model: string
  anchorMsgId: number
  elapsedMs: number
  ts: number
}

export interface SideChatState {
  convId: string
  busy: boolean
  input: string
  tools: boolean
  turns: SideChatTurn[]
}

export interface SideChatHistoryItem {
  role: 'user' | 'assistant'
  content: string
}

const TOOLS_KEY = 'dc-side-chat-tools'

function readToolsEnabled(): boolean {
  try {
    return localStorage.getItem(TOOLS_KEY) === '1'
  } catch {
    return false
  }
}

export const sideChatStore = createStore<SideChatState>({
  convId: '',
  busy: false,
  input: '',
  tools: readToolsEnabled(),
  turns: [],
})

export function resetSideChatConv(convId: string) {
  const s = sideChatStore.get()
  if (s.convId === convId) return
  sideChatStore.set({ convId, turns: [], busy: false, input: '' })
}

export function setSideChatInput(input: string) {
  sideChatStore.set({ input })
}

export function setSideChatTools(tools: boolean) {
  sideChatStore.set({ tools })
  try {
    localStorage.setItem(TOOLS_KEY, tools ? '1' : '0')
  } catch {
  }
}

export function resetSideChatContext() {
  const s = sideChatStore.get()
  if (s.busy || s.turns.length === 0) return
  sideChatStore.set({ turns: [] })
}

export function stopSideChatTurn(reqId: string) {
  const s = sideChatStore.get()
  const idx = s.turns.findIndex((t) => t.id === reqId)
  if (idx < 0 || s.turns[idx].status !== 'running') return
  sideChatStore.set({
    turns: s.turns.map((t, i) => (i === idx ? { ...t, status: 'stopped' as const } : t)),
    busy: false,
  })
}

function historyFor(turns: SideChatTurn[], question: string): SideChatHistoryItem[] {
  const messages: SideChatHistoryItem[] = []
  for (const t of turns) {
    if (t.status === 'done' && t.answer.trim()) {
      messages.push({ role: 'user', content: t.question })
      messages.push({ role: 'assistant', content: t.answer })
    }
  }
  messages.push({ role: 'user', content: question })
  return messages
}

export function beginSideChatTurn(convId: string, question: string) {
  const s = sideChatStore.get()
  const reqId = `sc-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  const turn: SideChatTurn = {
    id: reqId,
    question,
    answer: '',
    reasoning: '',
    status: 'running',
    error: '',
    role: '',
    model: '',
    anchorMsgId: 0,
    elapsedMs: 0,
    ts: Date.now(),
  }
  const turns = [...s.turns, turn]
  sideChatStore.set({ turns, convId, input: '', busy: true })
  return { reqId, messages: historyFor(turns.slice(0, -1), question) }
}

export function failSideChatTurn(reqId: string, message: string) {
  const s = sideChatStore.get()
  const idx = s.turns.findIndex((t) => t.id === reqId)
  if (idx < 0) return
  const turns = s.turns.map((t, i) =>
    i === idx ? { ...t, status: 'error' as const, error: message } : t,
  )
  sideChatStore.set({ turns, busy: false })
}

export function sideChatEventToStore(ev: {
  type: string
  conversation_id?: string
  conv_id?: string
  req_id?: string
  content?: string
  role?: string
  model?: string
  anchor_msg_id?: number
  elapsed_ms?: number
  kind?: string
  delta?: string
}) {
  const s = sideChatStore.get()
  const reqId = ev.req_id ?? ''
  if (!reqId) return
  const idx = s.turns.findIndex((t) => t.id === reqId)
  if (idx < 0) return
  if (s.turns[idx].status !== 'running') return
  if (ev.type === 'side_chat_delta') {
    const delta = ev.delta ?? ''
    if (!delta) return
    const reasoning = ev.kind === 'reasoning'
    const turns = s.turns.map((t, i) =>
      i === idx
        ? reasoning
          ? { ...t, reasoning: t.reasoning + delta }
          : { ...t, answer: t.answer + delta }
        : t,
    )
    sideChatStore.set({ turns })
    return
  }
  const done = ev.type === 'side_chat_done'
  const turns = s.turns.map((t, i) =>
    i === idx
      ? done
        ? {
            ...t,
            status: 'done' as const,
            answer: ev.content || t.answer,
            error: '',
            role: ev.role ?? '',
            model: ev.model ?? '',
            anchorMsgId: ev.anchor_msg_id ?? 0,
            elapsedMs: ev.elapsed_ms ?? 0,
          }
        : { ...t, status: 'error' as const, error: ev.content || '侧边咨询失败' }
      : t,
  )
  sideChatStore.set({ turns, busy: false })
}

export function useSideChat(): SideChatState {
  return useStore(sideChatStore, (s) => s)
}
