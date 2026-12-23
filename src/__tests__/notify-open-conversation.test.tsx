// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import App from '../App'
import { apiFetch } from '../api'
import { resetBootstrapForTest, sessionStore } from '../store/session'
import { messagesStore } from '../store/messages'

const { eventHandlers, openHandlers } = vi.hoisted(() => ({
  eventHandlers: new Map<string, Array<(p: unknown) => void>>(),
  openHandlers: [] as Array<(convId: string) => void>,
}))

const json = (data: unknown) => ({ ok: true, json: async () => data })

const CONVS = [
  { id: 'c1', title: '会话一', scenario: 'general', project_id: null, updated_at: '2026-01-01T00:00:00Z', created_at: '2026-01-01T00:00:00Z', model: '', expertise: [], skill: '' },
  { id: 'c2', title: '会话二', scenario: 'general', project_id: null, updated_at: '2026-01-01T00:00:00Z', created_at: '2026-01-01T00:00:00Z', model: '', expertise: [], skill: '' },
]

vi.mock('../api', () => ({
  apiFetch: vi.fn(async (url: string) => {
    if (url === '/api/config') {
      return json({
        roles: {
          main: { name: '大哥', dot: '兄', provider_id: 'deepseek', model: 'deepseek-chat', reasoning_effort: 'medium', api_format: 'openai', reasoning: false },
        },
        providers: [{ id: 'deepseek', name: 'DeepSeek' }],
        permission_mode: 'auto',
        scenes: {},
      })
    }
    if (url === '/api/projects') return json({ projects: [] })
    if (url === '/api/conversations') return json({ conversations: CONVS })
    if (url.includes('/messages/index')) return json({ conv_id: '', turns: [] })
    if (url.includes('/messages')) {
      const convId = url.includes('/c1/') ? 'c1' : 'c2'
      return json({
        conv_id: convId,
        messages: [{ id: convId === 'c1' ? 11 : 21, role: 'user', content: `${convId} 消息`, msg_type: 'normal', ts: 1, speaker: 'user' }],
        has_more: false,
        mode: '',
        gate: '',
        cost_total: 0,
        active_role: 'main',
        role_locked: false,
        plan_list: [],
      })
    }
    return json({})
  }),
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

let notifyMock: ReturnType<typeof vi.fn>

beforeAll(() => {
  notifyMock = vi.fn(async () => true)
  ;(window as unknown as { electronAPI?: Record<string, unknown> }).electronAPI = {
    winIsMaximized: vi.fn(async () => false),
    onMaximizedChanged: vi.fn(() => () => undefined),
    winMinimize: vi.fn(),
    winMaximizeToggle: vi.fn(),
    winClose: vi.fn(),
    logToFile: vi.fn(),
    onScreenshotCaptured: vi.fn(() => () => undefined),
    onScreenshotShortcutChanged: vi.fn(() => () => undefined),
    getScreenshotShortcut: vi.fn(async () => null),
    getScreenshotShortcutInfo: vi.fn(async () => ({ active: null, custom: null, source: 'none', fallbackFrom: null })),
    notifyTurnEnd: notifyMock,
    setTaskBadge: vi.fn(async () => true),
    onTaskBadgeReset: vi.fn(() => () => undefined),
    onOpenConversation: vi.fn((cb: (convId: string) => void) => {
      openHandlers.push(cb)
      return () => undefined
    }),
  }
  Element.prototype.scrollTo = Element.prototype.scrollTo || vi.fn()
  HTMLCanvasElement.prototype.getContext = (() => null) as unknown as typeof HTMLCanvasElement.prototype.getContext
})

beforeEach(() => {
  eventHandlers.clear()
  openHandlers.length = 0
  vi.mocked(apiFetch).mockClear()
  notifyMock.mockClear()
  resetBootstrapForTest()
  sessionStore.set({ activeConvId: '', runningConvIds: [] })
  messagesStore.set({ byConv: {} })
})

afterEach(() => cleanup())

const fire = (type: string, payload: Record<string, unknown> = {}) => {
  act(() => {
    for (const h of eventHandlers.get(type) ?? []) h({ ...payload, type })
  })
}

describe('通知点击回跳到对应会话', () => {
  it('点击通知回传会话 id：切到该会话并加载其消息', async () => {
    render(<App />)
    fireEvent.click(await screen.findByText('会话一'))
    await waitFor(() => expect(sessionStore.get().activeConvId).toBe('c1'))
    act(() => {
      for (const cb of openHandlers) cb('c2')
    })
    await waitFor(() => expect(sessionStore.get().activeConvId).toBe('c2'))
    await waitFor(() => expect(document.querySelector('[data-msg-id]')).not.toBeNull())
  })

  it('未知会话 id：刷新列表后仍不存在则不切换', async () => {
    render(<App />)
    fireEvent.click(await screen.findByText('会话一'))
    await waitFor(() => expect(sessionStore.get().activeConvId).toBe('c1'))
    vi.mocked(apiFetch).mockClear()
    act(() => {
      for (const cb of openHandlers) cb('ghost')
    })
    await waitFor(() => expect(apiFetch).toHaveBeenCalledWith('/api/conversations'))
    await new Promise((r) => setTimeout(r, 30))
    expect(sessionStore.get().activeConvId).toBe('c1')
  })

  it('done 事件的通知载荷带会话 id', async () => {
    render(<App />)
    await screen.findByText('会话二')
    fire('done', { conversation_id: 'c2', content: '本轮摘要' })
    await waitFor(() =>
      expect(notifyMock).toHaveBeenCalledWith(expect.objectContaining({ convId: 'c2', title: '会话二' })),
    )
  })
})

describe('通知接线（源码契约）', () => {
  it('main 进程点击通知时向渲染进程发送 open-conversation', () => {
    const src = readFileSync(join(process.cwd(), 'electron', 'main.cjs'), 'utf8')
    expect(src).toContain("const convId = typeof p.convId === 'string' ? p.convId : ''")
    expect(src).toContain("target.webContents.send('open-conversation', convId)")
  })

  it('preload 暴露 onOpenConversation 监听通道', () => {
    const src = readFileSync(join(process.cwd(), 'electron', 'preload.cjs'), 'utf8')
    expect(src).toContain('onOpenConversation: (cb) => {')
    expect(src).toContain("ipcRenderer.on('open-conversation', listener)")
  })
})
