// @vitest-environment jsdom
// 切换会话后消息区应停在最底部：jsdom 无布局/无 ResizeObserver，
// 用内置尺寸伪造 + ResizeObserver 桩驱动真实的高度变化通知链路。
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from '../App'
import { resetBootstrapForTest, sessionStore } from '../store/session'
import { messagesStore } from '../store/messages'

const json = (data: unknown) => ({ ok: true, json: async () => data })

const CONVS = [
  { id: 'c1', title: '会话一', scenario: 'general', project_id: null, updated_at: '2026-01-01T00:00:00Z', created_at: '2026-01-01T00:00:00Z', model: '', expertise: [], skill: '' },
  { id: 'c2', title: '会话二', scenario: 'general', project_id: null, updated_at: '2026-01-01T00:00:00Z', created_at: '2026-01-01T00:00:00Z', model: '', expertise: [], skill: '' },
]

const PAGE_IDS: Record<string, number[]> = {
  c1: [11, 12, 13, 14, 15, 16, 17, 18, 19, 20],
  c2: [21, 22, 23, 24, 25, 26, 27, 28, 29, 30],
}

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
        messages: PAGE_IDS[convId].map((id, i) => ({
          id,
          role: i % 2 === 0 ? 'user' : 'assistant',
          content: `${convId} 消息${id}`,
          msg_type: 'normal',
          ts: id,
          speaker: i % 2 === 0 ? 'user' : 'main',
        })),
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
  subscribeEvent: () => () => undefined,
}))

let msgH = 260
const viewH = 720
const msgCount = () => document.querySelectorAll('[data-msg-id]').length

class FakeResizeObserver {
  static instances: FakeResizeObserver[] = []
  private cb: ResizeObserverCallback
  private targets = new Set<Element>()

  constructor(cb: ResizeObserverCallback) {
    this.cb = cb
    FakeResizeObserver.instances.push(this)
  }

  observe(target: Element): void {
    this.targets.add(target)
  }

  unobserve(target: Element): void {
    this.targets.delete(target)
  }

  disconnect(): void {
    this.targets.clear()
  }

  static fire(): void {
    for (const ro of FakeResizeObserver.instances) {
      const entries = Array.from(ro.targets).map((target) => ({ target }) as ResizeObserverEntry)
      if (entries.length > 0) ro.cb(entries, ro as unknown as ResizeObserver)
    }
  }
}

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
  vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  Element.prototype.getBoundingClientRect = function (this: Element) {
    const height = this.hasAttribute('data-msg-id') ? msgH : 0
    return { top: 0, bottom: height, height, left: 0, right: 0, width: 0, x: 0, y: 0, toJSON: () => ({}) } as DOMRect
  }
})

beforeEach(() => {
  msgH = 260
  FakeResizeObserver.instances.length = 0
  resetBootstrapForTest()
  sessionStore.set({ activeConvId: '' })
  messagesStore.set({ byConv: {} })
})

afterEach(() => {
  cleanup()
})

function attachLayout(el: HTMLElement) {
  let top = 0
  Object.defineProperty(el, 'clientHeight', { get: () => viewH, configurable: true })
  Object.defineProperty(el, 'scrollHeight', {
    get: () => msgCount() * msgH + 60,
    configurable: true,
  })
  Object.defineProperty(el, 'scrollTop', {
    get: () => top,
    set: (v: number) => {
      top = Math.max(0, Math.min(v, el.scrollHeight - viewH))
    },
    configurable: true,
  })
}

async function settle(el: HTMLElement, quietMs = 200, maxMs = 3000) {
  const start = Date.now()
  let last = ''
  let lastChange = Date.now()
  for (;;) {
    const cur = `${el.scrollTop}|${el.scrollHeight}|${msgCount()}`
    if (cur !== last) {
      last = cur
      lastChange = Date.now()
    }
    if (Date.now() - start >= maxMs || Date.now() - lastChange >= quietMs) return
    await new Promise((r) => setTimeout(r, 40))
  }
}

async function openConv(title: string, lastMsgId: string) {
  fireEvent.click(await screen.findByText(title))
  await waitFor(() => expect(document.querySelector(`[data-msg-id="${lastMsgId}"]`)).not.toBeNull())
}

const chatArea = () => document.querySelector('.chat-area') as HTMLElement
const bottom = (el: HTMLElement) => el.scrollHeight - viewH

describe('切换会话后消息区停在最底部', () => {
  it('点击会话切换：新会话的消息区立即位于最底部', async () => {
    render(<App />)
    await openConv('会话一', '20')
    const el = chatArea()
    attachLayout(el)
    fireEvent.click(screen.getByText('会话二'))
    await waitFor(() => expect(document.querySelector('[data-msg-id="30"]')).not.toBeNull())
    await waitFor(() => expect(el.scrollTop).toBe(bottom(el)))
  })

  it('切换后的异步高度增长（图片/Markdown 加载）仍贴在底部', async () => {
    render(<App />)
    await openConv('会话一', '20')
    const el = chatArea()
    attachLayout(el)
    fireEvent.click(screen.getByText('会话二'))
    await waitFor(() => expect(document.querySelector('[data-msg-id="30"]')).not.toBeNull())
    await settle(el)
    expect(el.scrollTop).toBe(bottom(el))
    msgH += 140
    FakeResizeObserver.fire()
    expect(el.scrollTop).toBe(bottom(el))
  })

  it('上一个会话处于上滚状态时切换：新会话仍贴底并跟随后续高度增长', async () => {
    render(<App />)
    await openConv('会话一', '20')
    const el = chatArea()
    attachLayout(el)
    el.scrollTop = 80
    fireEvent.wheel(el, { deltaY: -120 })
    fireEvent.scroll(el)
    fireEvent.click(screen.getByText('会话二'))
    await waitFor(() => expect(document.querySelector('[data-msg-id="30"]')).not.toBeNull())
    await settle(el)
    expect(el.scrollTop).toBe(bottom(el))
    msgH += 140
    FakeResizeObserver.fire()
    expect(el.scrollTop).toBe(bottom(el))
  })

  it('切换后用户主动上滚阅读：异步高度增长不再把视图拉回底部', async () => {
    render(<App />)
    await openConv('会话一', '20')
    const el = chatArea()
    attachLayout(el)
    fireEvent.click(screen.getByText('会话二'))
    await waitFor(() => expect(document.querySelector('[data-msg-id="30"]')).not.toBeNull())
    await settle(el)
    expect(el.scrollTop).toBe(bottom(el))
    el.scrollTop = 100
    fireEvent.wheel(el, { deltaY: -120 })
    fireEvent.scroll(el)
    msgH += 140
    FakeResizeObserver.fire()
    expect(el.scrollTop).toBe(100)
  })
})
