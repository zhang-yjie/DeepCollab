// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from '../App'
import { FlowPanel } from '../components/FlowPanel'
import { MessageItem } from '../components/MessageItem'
import { jumpToLiveThinking, sessionStore } from '../store/session'
import { pipelineStore } from '../store/pipeline'
import { messagesStore, type ChatMessage } from '../store/messages'
import { subtasksStore } from '../store/subtasks'

const { eventHandlers } = vi.hoisted(() => ({
  eventHandlers: new Map<string, Array<(p: unknown) => void>>(),
}))

vi.mock('../api', () => ({
  apiFetch: vi.fn(async () => ({ ok: true, json: async () => ({}) })),
}))

vi.mock('../hooks/ws-manager', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  send: vi.fn(),
  getWsStatus: () => 'open',
  subscribeStatus: () => () => undefined,
  subscribeEvent: (type: string, fn: (p: unknown) => void) => {
    eventHandlers.set(type, [...(eventHandlers.get(type) ?? []), fn])
    return () => undefined
  },
}))

const CONV = 'conv-jump'

const mk = (over: Partial<ChatMessage>): ChatMessage => ({
  id: 'm1',
  convId: CONV,
  role: 'main',
  content: '',
  ts: 1,
  ...over,
})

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
  }
  Element.prototype.scrollTo = Element.prototype.scrollTo || vi.fn()
})

beforeEach(() => {
  eventHandlers.clear()
  act(() => {
    sessionStore.set({
      activeConvId: CONV,
      flowCollapsed: false,
      flowTab: 'prop',
      activeThinkingSegIds: [],
      liveThinkingJumpSeq: 0,
    })
    pipelineStore.set({ running: false, activeRole: 'main', confirm: null, planList: [] })
    messagesStore.set({ byConv: { [CONV]: [] } })
    subtasksStore.set({ byId: {}, order: [] })
  })
})

afterEach(() => cleanup())

describe('实时思考跟随（v3.96：再次思考不抢回，点击等待标签才跳回）', () => {
  it('收到 reasoning_start 时保留用户选定的历史思考段，不跳回实时内容', () => {
    act(() => sessionStore.set({ activeThinkingSegIds: ['s1'] }))
    render(<App />)
    fire('reasoning_start', { conversation_id: CONV, seg_id: 's2', role: 'main' })
    expect(sessionStore.get().activeThinkingSegIds).toEqual(['s1'])
    expect(sessionStore.get().liveThinkingJumpSeq).toBe(0)
  })

  it('jumpToLiveThinking：清空历史锁定、展开面板、切活动页并递增跳转信号', () => {
    act(() => sessionStore.set({ activeThinkingSegIds: ['s1', 's2'], flowCollapsed: true, flowTab: 'facts' }))
    act(() => jumpToLiveThinking())
    const s = sessionStore.get()
    expect(s.activeThinkingSegIds).toEqual([])
    expect(s.liveThinkingJumpSeq).toBe(1)
    expect(s.flowCollapsed).toBe(false)
    expect(s.flowTab).toBe('prop')
    act(() => jumpToLiveThinking())
    expect(sessionStore.get().liveThinkingJumpSeq).toBe(2)
  })

  it('无活动会话（activeConvId 为空）时调用 jumpToLiveThinking：清空锁定且不抛异常', () => {
    act(() =>
      sessionStore.set({ activeConvId: '', activeThinkingSegIds: ['s1'], flowCollapsed: true }),
    )
    expect(() => act(() => jumpToLiveThinking())).not.toThrow()
    const s = sessionStore.get()
    expect(s.activeThinkingSegIds).toEqual([])
    expect(s.liveThinkingJumpSeq).toBe(1)
    expect(s.flowCollapsed).toBe(false)
    expect(s.flowTab).toBe('prop')
  })

  it('点击「思考中…」等待标签 → 清空历史锁定并跳回最新思考', () => {
    act(() => sessionStore.set({ activeThinkingSegIds: ['old'] }))
    render(
      <MessageItem
        m={mk({
          streaming: true,
          flow: [{ kind: 'thinking', segId: 'live', role: 'main', text: '正在分析', ts: 1 }],
        })}
        copiedId={null}
        onCopy={() => undefined}
        onOpenDrawer={() => undefined}
      />,
    )
    fireEvent.click(screen.getByLabelText('跳到最新思考内容'))
    expect(sessionStore.get().activeThinkingSegIds).toEqual([])
    expect(sessionStore.get().liveThinkingJumpSeq).toBe(1)
  })

  it('跳转信号到达 → 从工具页签切回「思考」并滚到底部', async () => {
    act(() => {
      messagesStore.set({
        byConv: {
          [CONV]: [
            mk({
              id: 'm1',
              content: '正文',
              flow: [
                { kind: 'thinking', segId: 's1', role: 'main', text: '历史思考内容', done: true, ts: 1 },
                { kind: 'text', text: '正文', ts: 2 },
              ],
            }),
          ],
        },
      })
      sessionStore.set({ activeThinkingSegIds: ['s1'] })
    })
    const { container } = render(<FlowPanel />)
    expect(screen.getByText('历史思考内容')).toBeTruthy()
    fireEvent.click(screen.getByRole('tab', { name: /工具/ }))
    const scroll = container.querySelector('.pl-scroll') as HTMLElement
    let scrolledTo = -1
    Object.defineProperty(scroll, 'scrollHeight', { value: 500, configurable: true })
    Object.defineProperty(scroll, 'scrollTop', {
      configurable: true,
      get: () => scrolledTo,
      set: (v: number) => {
        scrolledTo = v
      },
    })
    act(() => jumpToLiveThinking())
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: '思考' }).className).toContain('active'),
    )
    await waitFor(() => expect(scrolledTo).toBe(500))
  })
})
