// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import App from '../App'
import { sessionStore } from '../store/session'
import { pipelineStore } from '../store/pipeline'
import { messagesStore } from '../store/messages'
import { send } from '../hooks/ws-manager'

vi.mock('../api', () => ({
  apiFetch: vi.fn(async () => ({ ok: true, json: async () => ({}) })),
}))
vi.mock('../hooks/ws-manager', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  send: vi.fn(),
  getWsStatus: () => 'open',
  subscribeStatus: () => () => undefined,
  subscribeEvent: vi.fn((type: string, handler: (p: unknown) => void) => {
    eventHandlers.set(type, [...(eventHandlers.get(type) ?? []), handler])
    return () => undefined
  }),
}))

const CONV = 'conv-steer-seq'

const { eventHandlers } = vi.hoisted(() => ({
  eventHandlers: new Map<string, Array<(p: unknown) => void>>(),
}))

const fire = (type: string, payload: Record<string, unknown> = {}) => {
  act(() => {
    for (const h of eventHandlers.get(type) ?? []) h({ ...payload, type })
  })
}

const sentMsgs = () =>
  (send as unknown as { mock: { calls: [Record<string, unknown>][] } }).mock.calls.map((c) => c[0])
const chatMsgs = () => sentMsgs().filter((m) => m.type === 'chat')
const doneEv = (content: string) => ({
  conversation_id: CONV,
  content,
  speaker: 'main',
  mode: 'solo',
  msg_id: 1,
  cost_total: 0,
  tokens_total: 0,
})

beforeAll(() => {
  ;(window as unknown as { electronAPI?: Record<string, unknown> }).electronAPI = {
    winIsMaximized: vi.fn(async () => false),
    onMaximizedChanged: vi.fn(() => () => undefined),
    winMinimize: vi.fn(),
    winMaximizeToggle: vi.fn(),
    winClose: vi.fn(),
    logToFile: vi.fn(),
    onScreenshotCaptured: vi.fn(() => () => undefined),
  }
  Element.prototype.scrollTo = Element.prototype.scrollTo || vi.fn()
})

beforeEach(() => {
  eventHandlers.clear()
  ;(send as unknown as { mockClear: () => void }).mockClear()
  act(() => {
    sessionStore.set({ activeConvId: CONV })
    pipelineStore.set({ running: false, confirm: null })
    messagesStore.set({ byConv: { [CONV]: [] } })
  })
})

afterEach(() => cleanup())

const ta = () => document.querySelector('textarea') as HTMLTextAreaElement

const sendText = (text: string) => {
  fireEvent.change(ta(), { target: { value: text } })
  fireEvent.keyDown(ta(), { key: 'Enter' })
}

describe('待发队列逐条投递', () => {
  it('连发两条待发 → 首个 done 只投递第一条，本轮进行中事件到达后第二个 done 再投递第二条', async () => {
    render(<App />)
    act(() => pipelineStore.set({ running: true }))
    sendText('第一条')
    sendText('第二条')
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(2))
    expect(chatMsgs().length).toBe(0)

    fire('done', doneEv('答一'))
    await waitFor(() => expect(chatMsgs().length).toBe(1))
    expect(chatMsgs()[0].content).toBe('第一条')
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(1))

    fire('start', { conversation_id: CONV })
    fire('done', doneEv('答二'))
    await waitFor(() => expect(chatMsgs().length).toBe(2))
    expect(chatMsgs()[1].content).toBe('第二条')
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(0))
  })

  it('首个 done 后没有本轮进行中事件 → 第二个 done 不连发第二条（避免抢同一会话锁）', async () => {
    render(<App />)
    act(() => pipelineStore.set({ running: true }))
    sendText('甲')
    sendText('乙')
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(2))

    fire('done', doneEv('答甲'))
    await waitFor(() => expect(chatMsgs().length).toBe(1))
    expect(chatMsgs()[0].content).toBe('甲')

    fire('done', doneEv('答乙'))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 60))
    })
    expect(chatMsgs().length).toBe(1)
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(1))

    fireEvent.click(document.querySelector('.ia-steer-rm') as HTMLButtonElement)
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(0))
  })
})
