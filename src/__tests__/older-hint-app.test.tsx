// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import App from '../App'
import { sessionStore } from '../store/session'
import { clearConversationMessages, messagesStore, setConvHasMore } from '../store/messages'

type Json = Record<string, unknown>

const CONV = 'conv-older'

const page = (from: number, to: number, hasMore: boolean): Json => ({
  conv_id: CONV,
  messages: Array.from({ length: Math.max(0, to - from + 1) }, (_, i) => ({
    id: from + i,
    role: 'user',
    content: `消息${from + i}`,
    msg_type: 'normal',
    source: 'direct',
    speaker: 'user',
  })),
  has_more: hasMore,
  mode: '',
  gate: '',
  cost_total: 0,
})

const jsonResponse = (payload: Json) => ({ ok: true, json: async () => payload })

let messagesCalls: string[] = []
let firstPage: Json = page(41, 50, true)
let olderPage: Json | null = null

vi.mock('../api', () => ({
  apiFetch: vi.fn(async (path: string) => {
    if (path.includes('/messages/index')) {
      return jsonResponse({
        conv_id: CONV,
        turns: [
          { id: 25, snippet: '更早的提问（未加载）' },
          ...Array.from({ length: 10 }, (_, i) => ({ id: 41 + i, snippet: `消息${41 + i}` })),
        ],
      })
    }
    if (path.includes('/context')) return jsonResponse({ ok: true })
    if (path.includes('/collab/status')) return jsonResponse({ ok: true, active: false })
    if (path.includes('/messages')) {
      messagesCalls.push(path)
      if (path.includes('around_id=')) return jsonResponse(page(20, 29, true))
      if (path.includes('before_id=')) {
        if (olderPage) return jsonResponse(olderPage)
        const before = Number(new URLSearchParams(path.split('?')[1] || '').get('before_id') || 0)
        const end = before - 1
        const start = Math.max(1, end - 9)
        return jsonResponse(page(start, end, start > 1))
      }
      if (path.includes('limit=10')) return jsonResponse(firstPage)
      return jsonResponse(page(1, 50, false))
    }
    return jsonResponse({})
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
  messagesCalls = []
  firstPage = page(41, 50, true)
  olderPage = null
  act(() => {
    messagesStore.set({ byConv: {} })
    clearConversationMessages(CONV)
    setConvHasMore(CONV, true)
    sessionStore.set({ activeConvId: CONV })
  })
})

afterEach(() => {
  cleanup()
})

const olderBar = () => document.querySelector('.older-bar') as HTMLElement | null

const barBeforeFirstGroup = () => {
  const area = document.querySelector('.chat-area') as HTMLElement
  const bar = area.querySelector('.older-bar') as HTMLElement | null
  const firstGroup = area.querySelector('[data-msg-group]') as HTMLElement | null
  return { bar, firstGroup }
}

describe('更早消息提示条（App 集成）', () => {
  it('还有更早消息时展示区顶部出现「加载更早消息」按钮', async () => {
    render(<App />)
    await waitFor(() => expect(document.querySelector('[data-msg-group]')).not.toBeNull())
    const bar = olderBar()
    expect(bar).not.toBeNull()
    expect(bar?.textContent).toContain('加载更早消息')
  })

  it('点击按钮先在已加载数据里上翻窗口，内存不足时才按 before_id 请求，按钮仍位于消息组之前', async () => {
    render(<App />)
    await waitFor(() => expect(document.querySelector('[data-msg-id="46"]')).not.toBeNull())
    fireEvent.click(olderBar() as HTMLElement)
    await waitFor(() => expect(document.querySelector('[data-msg-id="45"]')).not.toBeNull())
    expect(messagesCalls.some((p) => p.includes('before_id='))).toBe(false)
    for (let i = 0; i < 4; i++) fireEvent.click(olderBar() as HTMLElement)
    await waitFor(() => expect(document.querySelector('[data-msg-id="41"]')).not.toBeNull())
    expect(messagesCalls.some((p) => p.includes('before_id='))).toBe(false)
    fireEvent.click(olderBar() as HTMLElement)
    await waitFor(() => expect(messagesCalls.some((p) => p.includes('before_id=41'))).toBe(true))
    const { bar, firstGroup } = barBeforeFirstGroup()
    expect(bar).not.toBeNull()
    expect(firstGroup).not.toBeNull()
    expect(Boolean(bar!.compareDocumentPosition(firstGroup!) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true)
  })

  it('加载到最早（has_more=false）后按钮隐藏', async () => {
    olderPage = page(36, 45, false)
    render(<App />)
    await waitFor(() => expect(document.querySelector('[data-msg-id="46"]')).not.toBeNull())
    fireEvent.click(olderBar() as HTMLElement)
    for (let i = 0; i < 5; i++) fireEvent.click(olderBar() as HTMLElement)
    await waitFor(() => expect(messagesCalls.some((p) => p.includes('before_id='))).toBe(true))
    await waitFor(() => expect(document.querySelector('.older-bar')).toBeFalsy())
  })

  it('内容不足一屏、未发生滚动时按钮仍可点击加载更早一页', async () => {
    firstPage = page(46, 50, true)
    render(<App />)
    await waitFor(() => expect(document.querySelector('[data-msg-id="46"]')).not.toBeNull())
    expect(document.querySelectorAll('[data-msg-group]').length).toBe(5)
    expect(messagesCalls.some((p) => p.includes('before_id='))).toBe(false)
    const bar = olderBar()
    expect(bar).not.toBeNull()
    fireEvent.click(bar as HTMLElement)
    await waitFor(() => expect(messagesCalls.some((p) => p.includes('before_id=46'))).toBe(true))
    await waitFor(() => expect(document.querySelector('[data-msg-id="45"]')).not.toBeNull())
  })

  it('提示条为流内静态布局，定位到未加载的更早用户消息后仍位于消息组之前', async () => {
    const css = readFileSync(resolve(process.cwd(), 'src/App.css'), 'utf-8')
    const start = css.indexOf('.older-bar {')
    const rule = css.slice(start, css.indexOf('}', start))
    expect(start).toBeGreaterThan(-1)
    expect(rule).not.toMatch(/position:\s*(absolute|fixed)/)
    expect(rule).not.toMatch(/z-index/)

    render(<App />)
    await waitFor(() => expect(document.querySelector('[data-msg-id="46"]')).not.toBeNull())
    const tab = Array.from(document.querySelectorAll('[role="tab"]')).find((t) =>
      (t.textContent || '').startsWith('对话'),
    ) as HTMLElement
    fireEvent.click(tab)
    const item = await waitFor(() => {
      const el = Array.from(document.querySelectorAll('.pl-usermsgs li')).find((li) =>
        (li.textContent || '').includes('更早的提问'),
      ) as HTMLElement | undefined
      expect(el).toBeTruthy()
      return el as HTMLElement
    })
    fireEvent.click(item)
    await waitFor(() => expect(messagesCalls.some((p) => p.includes('around_id=25'))).toBe(true))
    await waitFor(() => expect(document.querySelector('[data-msg-id="25"]')).not.toBeNull())
    const { bar, firstGroup } = barBeforeFirstGroup()
    expect(bar).not.toBeNull()
    expect(firstGroup).not.toBeNull()
    expect(Boolean(bar!.compareDocumentPosition(firstGroup!) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true)
  })
})
