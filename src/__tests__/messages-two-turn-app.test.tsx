// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from '../App'
import {
  appendMessage,
  clearConversationMessages,
  messagesStore,
  prependOlderMessages,
  setFollowingLatest,
  startStreamingMessage,
  streamingEventToStore,
  trimToLatestWindow,
  type ChatMessage,
} from '../store/messages'
import { sessionStore } from '../store/session'

type Json = Record<string, unknown>

const handlers = new Map<string, Set<(ev: Json) => void>>()
let currentRows: Json[] = []

const jsonResponse = (payload: Json) => ({ ok: true, json: async () => payload })

const convDetail = (): Json => ({
  conv_id: 'conv-two',
  messages: currentRows,
  has_more: false,
  mode: '',
  gate: '',
  cost_total: 0,
  active_role: 'main',
  role_locked: false,
  turn_done: true,
})

vi.mock('../api', () => ({
  apiFetch: vi.fn(async (path: string) => {
    if (path.includes('/messages')) return jsonResponse(convDetail())
    return jsonResponse({})
  }),
}))

vi.mock('../hooks/ws-manager', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  send: vi.fn(() => true),
  getWsStatus: () => 'open',
  subscribeStatus: () => () => undefined,
  subscribeEvent: (type: string, fn: (ev: Json) => void) => {
    const set = handlers.get(type) ?? new Set()
    set.add(fn)
    handlers.set(type, set)
    return () => { set.delete(fn) }
  },
}))

const emit = (type: string, ev: Json) => {
  act(() => {
    for (const fn of handlers.get(type) ?? []) fn(ev)
  })
}

const domIds = () =>
  Array.from(document.querySelectorAll('[data-msg-id]')).map((el) => el.getAttribute('data-msg-id'))

const sendText = (text: string) => {
  const ta = screen.getByLabelText('消息输入') as HTMLTextAreaElement
  fireEvent.change(ta, { target: { value: text } })
  fireEvent.keyDown(ta, { key: 'Enter' })
}

const c1 = () => messagesStore.get().byConv['c1'] ?? []

const turns = (startId: number, count: number, ts: number): ChatMessage[] => {
  const out: ChatMessage[] = []
  let id = startId
  for (let i = 0; i < count; i++) {
    out.push({ id: String(id), convId: 'c1', role: 'user', content: `u${id}`, ts })
    id++
    out.push({ id: String(id), convId: 'c1', role: 'main', content: `a${id}`, ts })
    id++
  }
  return out
}

const backend = (list: ChatMessage[]): Array<Record<string, unknown>> =>
  list.map((m) => ({
    id: m.id,
    role: m.role === 'user' ? 'user' : 'assistant',
    speaker: m.role === 'user' ? 'user' : 'main',
    msg_type: 'normal',
    content: m.content,
  }))

beforeAll(() => {
  ;(window as unknown as { electronAPI?: Record<string, unknown> }).electronAPI = {
    winIsMaximized: vi.fn(async () => false),
    onMaximizedChanged: vi.fn(() => () => undefined),
    winMinimize: vi.fn(),
    winMaximizeToggle: vi.fn(),
    winClose: vi.fn(),
    logToFile: vi.fn(),
  }
  Element.prototype.scrollTo = Element.prototype.scrollTo || vi.fn()
})

beforeEach(() => {
  handlers.clear()
  currentRows = []
  act(() => {
    messagesStore.set({ byConv: {} })
    clearConversationMessages('c1')
    setFollowingLatest('c1', true)
    sessionStore.set({ activeConvId: 'conv-two', conversations: [] })
  })
})

afterEach(() => {
  cleanup()
})

describe('连发两条消息的窗口保留', () => {
  it('第一轮回复已落库、用户行仍是本地行时，第二条消息不会切掉第一轮', () => {
    const now = Date.now()
    messagesStore.set({
      byConv: {
        c1: [
          { id: 'u-1', clientId: 'u-1', convId: 'c1', role: 'user', content: '第一个问题', ts: now, optimistic: true },
          { id: '2', convId: 'c1', role: 'main', content: '第一轮回复', ts: now + 1 },
        ],
      },
    })

    appendMessage('c1', {
      id: 'u-2',
      clientId: 'u-2',
      role: 'user',
      content: '第二个问题',
      ts: now + 2,
      optimistic: true,
    })
    startStreamingMessage('c1')
    streamingEventToStore({ type: 'token', delta: '第二轮回复', conversation_id: 'c1' })

    const contents = c1().map((m) => m.content)
    expect(contents).toContain('第一个问题')
    expect(contents).toContain('第一轮回复')
    expect(contents).toContain('第二个问题')
    expect(contents).toContain('第二轮回复')
  })

  it('App 内两轮问答：发第二条消息后第一轮问答仍在展示区', async () => {
    render(<App />)
    await waitFor(() => expect(screen.getByLabelText('消息输入')).toBeTruthy())

    sendText('第一个问题')
    emit('token', { type: 'token', delta: '第一轮回复', conversation_id: 'conv-two' })
    emit('done', {
      type: 'done',
      conversation_id: 'conv-two',
      content: '第一轮回复',
      speaker: 'main',
      msg_id: 2,
    })
    await act(async () => { await new Promise((r) => setTimeout(r, 30)) })
    expect(document.body.textContent).toContain('第一个问题')

    sendText('第二个问题')
    emit('token', { type: 'token', delta: '第二轮回复', conversation_id: 'conv-two' })
    emit('done', {
      type: 'done',
      conversation_id: 'conv-two',
      content: '第二轮回复',
      speaker: 'main',
      msg_id: 4,
    })
    await act(async () => { await new Promise((r) => setTimeout(r, 30)) })

    expect(document.body.textContent).toContain('第一个问题')
    expect(document.body.textContent).toContain('第一轮回复')
    expect(document.body.textContent).toContain('第二个问题')
    expect(document.body.textContent).toContain('第二轮回复')
    expect(domIds()).toHaveLength(4)
  })

  it('窗口被上翻历史挤出后回最新侧，本轮乐观用户行仍可在流式行之前回补', () => {
    const stale = Date.now() - 60_000
    messagesStore.set({ byConv: { c1: turns(100, 7, stale) } })
    appendMessage('c1', { id: 'u-new', role: 'user', content: '新问题', ts: stale, optimistic: true })
    startStreamingMessage('c1')
    streamingEventToStore({ type: 'token', delta: '正在输出', conversation_id: 'c1' })

    prependOlderMessages('c1', backend(turns(1, 6, stale)), 'shift')
    trimToLatestWindow('c1')

    const list = c1()
    const user = list.find((m) => m.content === '新问题')
    const live = list.find((m) => m.streaming)
    expect(user).toBeTruthy()
    expect(live?.content).toBe('正在输出')
    expect(list.indexOf(user as ChatMessage)).toBeLessThan(list.indexOf(live as ChatMessage))
  })
})
