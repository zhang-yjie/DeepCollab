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

const CONV = 'conv-busy'
const IMG = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=='

const { eventHandlers } = vi.hoisted(() => ({
  eventHandlers: new Map<string, Array<(p: unknown) => void>>(),
}))

const fire = (type: string, payload: Record<string, unknown> = {}) => {
  act(() => {
    for (const h of eventHandlers.get(type) ?? []) h({ ...payload, type })
  })
}
type ShotCb = (r: { canceled?: boolean; imageDataUrl?: string; error?: string }) => void
const shotCbs: ShotCb[] = []

const sentMsgs = () =>
  (send as unknown as { mock: { calls: [Record<string, unknown>][] } }).mock.calls.map((c) => c[0])
const chatMsgs = () => sentMsgs().filter((m) => m.type === 'chat')

beforeAll(() => {
  ;(window as unknown as { electronAPI?: Record<string, unknown> }).electronAPI = {
    winIsMaximized: vi.fn(async () => false),
    onMaximizedChanged: vi.fn(() => () => undefined),
    winMinimize: vi.fn(),
    winMaximizeToggle: vi.fn(),
    winClose: vi.fn(),
    logToFile: vi.fn(),
    onScreenshotCaptured: (cb: ShotCb) => {
      shotCbs.push(cb)
      return () => undefined
    },
  }
  Element.prototype.scrollTo = Element.prototype.scrollTo || vi.fn()
})

beforeEach(() => {
  shotCbs.length = 0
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

const addImage = async () => {
  await waitFor(() => expect(shotCbs.length).toBeGreaterThan(0))
  act(() => shotCbs[shotCbs.length - 1]({ imageDataUrl: IMG }))
  shotCbs.length = 0
  await waitFor(() => expect(document.querySelectorAll('.ia-thumb').length).toBe(1))
}

const addFile = async (file: File) => {
  const input = document.querySelector('input[type="file"]') as HTMLInputElement
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  fireEvent.change(input)
  await waitFor(() => expect(document.querySelectorAll('.ia-attach-chip').length).toBe(1))
}

const sendText = (text: string) => {
  fireEvent.change(ta(), { target: { value: text } })
  fireEvent.keyDown(ta(), { key: 'Enter' })
}

describe('运行中发送：图片/附件随消息发出且待发区清空', () => {
  it('运行中发送带图消息 → 不发送 stop，只入待发队列，本轮结束后自动转 chat 且携带 images', async () => {
    render(<App />)
    await addImage()
    act(() => pipelineStore.set({ running: true }))
    sendText('看图说话')
    expect(sentMsgs().some((m) => m.type === 'stop')).toBe(false)
    expect(chatMsgs().length).toBe(0)
    await waitFor(() => expect(document.querySelectorAll('.ia-thumb').length).toBe(0))
    const queued = document.querySelector('.ia-steer.queued') as HTMLElement | null
    expect(queued).not.toBeNull()
    expect(queued?.textContent).toContain('看图说话')
    expect(queued?.textContent).toContain('立即发送')
    expect(ta().value).toBe('')
    fire('pipeline_abort', { conversation_id: CONV, abort_reason: 'user' })
    await waitFor(() => expect(chatMsgs().length).toBe(1))
    expect(chatMsgs()[0].content).toBe('看图说话')
    expect(chatMsgs()[0].images).toEqual([IMG])
    expect(sentMsgs().some((m) => m.type === 'stop')).toBe(false)
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(0))
    const list = messagesStore.get().byConv[CONV] || []
    const userMsgs = list.filter((m) => m.role === 'user')
    expect(userMsgs.length).toBe(1)
    expect(userMsgs[userMsgs.length - 1].content).toBe('看图说话')
    expect(userMsgs[userMsgs.length - 1].images).toEqual([IMG])
  })

  it('运行中发送带附件消息 → 排队后转 chat 携带 files，附件芯片清空', async () => {
    render(<App />)
    await addFile(new File(['x'], 'note.txt', { type: 'text/plain' }))
    act(() => pipelineStore.set({ running: true }))
    sendText('看附件')
    expect(chatMsgs().length).toBe(0)
    fire('pipeline_abort', { conversation_id: CONV, abort_reason: 'user' })
    await waitFor(() => expect(chatMsgs().length).toBe(1))
    expect(chatMsgs()[0].files).toEqual(['note.txt'])
    await waitFor(() => expect(document.querySelectorAll('.ia-attach-chip').length).toBe(0))
  })

  it('运行中发送 @角色 消息 → 不打断也不拒绝，排队转 chat 时正文保留 @角色 且占位角色为该角色', async () => {
    render(<App />)
    act(() => pipelineStore.set({ running: true }))
    sendText('@专家 请复核这段逻辑')
    expect(sentMsgs().some((m) => m.type === 'stop')).toBe(false)
    const queued = document.querySelector('.ia-steer.queued') as HTMLElement | null
    expect(queued).not.toBeNull()
    expect(queued?.textContent).toContain('请复核这段逻辑')
    fire('pipeline_abort', { conversation_id: CONV, abort_reason: 'user' })
    await waitFor(() => expect(chatMsgs().length).toBe(1))
    expect(chatMsgs()[0].content).toBe('@专家 请复核这段逻辑')
    const streaming = (messagesStore.get().byConv[CONV] || []).filter((m) => m.streaming === true)
    expect(streaming.length).toBeGreaterThan(0)
    expect(streaming[streaming.length - 1].role).toBe('expert')
  })
})

describe('待发条目交互：立即发送 / 删除', () => {
  it('运行中点击待发条目 → 发出 stop 与该消息 chat（含图），条目消失', async () => {
    render(<App />)
    await addImage()
    act(() => pipelineStore.set({ running: true }))
    sendText('马上停一下')
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(1))
    fireEvent.click(document.querySelector('.ia-steer-main') as HTMLButtonElement)
    await waitFor(() => expect(chatMsgs().length).toBe(1))
    expect(sentMsgs().some((m) => m.type === 'stop')).toBe(true)
    expect(chatMsgs()[0].content).toBe('马上停一下')
    expect(chatMsgs()[0].images).toEqual([IMG])
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(0))
    const userMsgs = (messagesStore.get().byConv[CONV] || []).filter((m) => m.role === 'user')
    expect(userMsgs.length).toBe(1)
  })

  it('运行中点击待发条目删除图标 → 条目消失且不发 stop/chat', async () => {
    render(<App />)
    act(() => pipelineStore.set({ running: true }))
    sendText('误输入的内容')
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(1))
    fireEvent.click(document.querySelector('.ia-steer-rm') as HTMLButtonElement)
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(0))
    expect(chatMsgs().length).toBe(0)
    expect(sentMsgs().some((m) => m.type === 'stop')).toBe(false)
  })

  it('非运行状态下点击待发条目 → 只发 chat 不发 stop', async () => {
    render(<App />)
    act(() => pipelineStore.set({ running: true }))
    sendText('排队内容')
    await waitFor(() => expect(document.querySelectorAll('.ia-steer').length).toBe(1))
    act(() => pipelineStore.set({ running: false }))
    fireEvent.click(document.querySelector('.ia-steer-main') as HTMLButtonElement)
    await waitFor(() => expect(chatMsgs().length).toBe(1))
    expect(sentMsgs().some((m) => m.type === 'stop')).toBe(false)
  })
})

describe('非运行中发送回归', () => {
  it('非运行中发送带图消息 → chat 仍携带 images 且不发 stop（正常路径回归）', async () => {
    render(<App />)
    await addImage()
    sendText('普通发送')
    await waitFor(() => expect(chatMsgs().length).toBe(1))
    expect(chatMsgs()[0].images).toEqual([IMG])
    expect(sentMsgs().some((m) => m.type === 'stop')).toBe(false)
  })
})
