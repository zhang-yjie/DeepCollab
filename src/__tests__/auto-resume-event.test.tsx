// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, waitFor } from '@testing-library/react'
import App from '../App'
import { sessionStore } from '../store/session'
import { pipelineStore } from '../store/pipeline'
import { messagesStore } from '../store/messages'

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

const CONV = 'conv-auto-resume'
const OTHER = 'conv-other'
const { eventHandlers } = vi.hoisted(() => ({
  eventHandlers: new Map<string, Array<(p: unknown) => void>>(),
}))

const fire = (type: string, payload: Record<string, unknown> = {}) => {
  act(() => {
    for (const h of eventHandlers.get(type) ?? []) h({ ...payload, type })
  })
}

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
  act(() => {
    sessionStore.set({ activeConvId: CONV, runningConvIds: [] })
    pipelineStore.set({ running: false, confirm: null })
    messagesStore.set({ byConv: { [CONV]: [], [OTHER]: [] } })
  })
})

afterEach(() => cleanup())

const textsOf = (convId: string) =>
  (messagesStore.get().byConv[convId] ?? []).map((m) => m.content || '').join('\n')

describe('auto_resume 事件（崩溃/中断自动续跑）', () => {
  it('当前会话：置运行态并提示续跑进度', async () => {
    render(<App />)
    fire('auto_resume', {
      conversation_id: CONV,
      retry_no: 1,
      limit: 3,
      abort_reason: 'llm_error',
      resume_source: 'inline',
    })
    await waitFor(() => expect(pipelineStore.get().running).toBe(true))
    expect(sessionStore.get().runningConvIds).toContain(CONV)
    await waitFor(() => expect(textsOf(CONV)).toContain('系统已自动续跑 1/3'))
    expect(textsOf(CONV)).toContain('llm_error')
  })

  it('非活动会话：只标记该会话运行中，不改动全局 running', async () => {
    render(<App />)
    fire('auto_resume', { conversation_id: OTHER, retry_no: 2, limit: 3, resume_source: 'startup' })
    await waitFor(() => expect(sessionStore.get().runningConvIds).toContain(OTHER))
    expect(pipelineStore.get().running).toBe(false)
    expect(textsOf(OTHER)).toContain('系统已自动续跑 2/3')
  })
})
