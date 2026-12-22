// @vitest-environment jsdom
// 右侧「对话」页签点击定位的 App 级回归：
// 点击条目后目标消息必须成为展示区首组（屏幕顶端即被点击的那条），
// 且 scrollTo 的落点对齐该组（用假布局把组偏移映射为 id*1000 以便断言）。
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from '../App'
import { sessionStore } from '../store/session'
import { clearConversationMessages, messagesStore, setConvHasMore } from '../store/messages'

type Json = Record<string, unknown>

const page = (from: number, to: number, hasMore: boolean): Json => ({
  conv_id: 'conv-paging',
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

let aroundCalled = 0
let scrollCalls: Array<{ top: number; behavior: string }> = []

vi.mock('../api', () => ({
  apiFetch: vi.fn(async (path: string) => {
    if (path.includes('/messages/index')) {
      return jsonResponse({
        conv_id: 'conv-paging',
        turns: [
          { id: 25, snippet: '更早的提问（未加载）' },
          ...Array.from({ length: 10 }, (_, i) => ({ id: 41 + i, snippet: `消息${41 + i}` })),
        ],
      })
    }
    if (path.includes('/context')) return jsonResponse({ ok: true })
    if (path.includes('/collab/status')) return jsonResponse({ ok: true, active: false })
    if (path.includes('/messages')) {
      if (path.includes('around_id=')) {
        aroundCalled++
        return jsonResponse(page(20, 29, true))
      }
      if (path.includes('before_id=')) return jsonResponse(page(1, 40, false))
      if (path.includes('after_id=')) return jsonResponse({ ...page(0, -1, false), messages: [] })
      if (path.includes('limit=10')) return jsonResponse(page(41, 50, true))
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
})

beforeEach(() => {
  aroundCalled = 0
  scrollCalls = []
  ;(Element.prototype as unknown as { getBoundingClientRect: () => DOMRect }).getBoundingClientRect = function (
    this: Element,
  ) {
    const gid = this.getAttribute('data-group-id')
    const top = gid ? Number(gid) * 1000 : 0
    return {
      top,
      bottom: top + 500,
      left: 0,
      right: 100,
      width: 100,
      height: 500,
      x: 0,
      y: top,
      toJSON: () => ({}),
    } as DOMRect
  }
  ;(Element.prototype as unknown as { scrollTo: (a: { top: number; behavior: string }) => void }).scrollTo = (arg) => {
    scrollCalls.push(arg)
  }
  act(() => {
    messagesStore.set({ byConv: {} })
    clearConversationMessages('conv-paging')
    setConvHasMore('conv-paging', true)
    sessionStore.set({ activeConvId: 'conv-paging' })
  })
})

afterEach(() => {
  cleanup()
})

const groupIds = () =>
  Array.from(document.querySelectorAll('[data-msg-group]')).map((e) => e.getAttribute('data-group-id'))

const clickTurn = (snippet: string) => {
  const li = Array.from(document.querySelectorAll('.pl-usermsgs li')).find((el) =>
    (el.textContent || '').includes(snippet),
  )
  if (!li) throw new Error(`对话页签条目缺失: ${snippet}`)
  act(() => {
    fireEvent.click(li)
  })
}

const openTurnsTab = () => {
  const tab = Array.from(document.querySelectorAll('[role="tab"]')).find((t) =>
    (t.textContent || '').startsWith('对话'),
  )
  if (!tab) throw new Error('对话页签缺失')
  act(() => {
    fireEvent.click(tab)
  })
}

describe('对话页签点击定位（App 集成）', () => {
  it('点击未加载轮次：around 拉取后目标成为首组并滚动对齐该组', async () => {
    render(<App />)
    await waitFor(() => expect(groupIds().length).toBeGreaterThan(0))
    expect(groupIds()).toEqual(['46', '47', '48', '49', '50'])

    openTurnsTab()
    await screen.findByText('更早的提问（未加载）')
    scrollCalls = []
    clickTurn('更早的提问（未加载）')
    await waitFor(() => expect(aroundCalled).toBeGreaterThan(0))
    await new Promise((r) => setTimeout(r, 80))

    expect(groupIds()).toEqual(['25', '26', '27', '28', '29'])
    expect(scrollCalls.length).toBeGreaterThan(0)
    expect(scrollCalls[scrollCalls.length - 1]).toEqual({ top: 25 * 1000 - 16, behavior: 'auto' })
  })

  it('点击已加载轮次：目标组直接顶到容器顶部', async () => {
    render(<App />)
    await waitFor(() => expect(groupIds().length).toBeGreaterThan(0))
    expect(groupIds()).toEqual(['46', '47', '48', '49', '50'])

    openTurnsTab()
    await waitFor(() => expect(document.querySelectorAll('.pl-usermsgs li').length).toBeGreaterThan(0))
    scrollCalls = []
    clickTurn('消息48')

    expect(groupIds()).toEqual(['46', '47', '48', '49', '50'])
    expect(scrollCalls.length).toBeGreaterThan(0)
    expect(scrollCalls[scrollCalls.length - 1]).toEqual({ top: 48 * 1000 - 16, behavior: 'auto' })
  })

  it('重复点击同一已加载目标：两次 scrollTo 落点一致且组序列不变', async () => {
    render(<App />)
    await waitFor(() => expect(groupIds().length).toBeGreaterThan(0))
    expect(groupIds()).toEqual(['46', '47', '48', '49', '50'])

    openTurnsTab()
    await waitFor(() => expect(document.querySelectorAll('.pl-usermsgs li').length).toBeGreaterThan(0))
    scrollCalls = []
    clickTurn('消息48')
    await new Promise((r) => setTimeout(r, 60))
    expect(scrollCalls.length).toBeGreaterThan(0)
    const firstLanding = scrollCalls[scrollCalls.length - 1]
    const firstWindow = groupIds()
    expect(firstLanding).toEqual({ top: 48 * 1000 - 16, behavior: 'auto' })

    clickTurn('消息48')
    await new Promise((r) => setTimeout(r, 60))
    expect(scrollCalls[scrollCalls.length - 1]).toEqual(firstLanding)
    expect(groupIds()).toEqual(firstWindow)
    expect(groupIds()).toEqual(['46', '47', '48', '49', '50'])
  })
})
