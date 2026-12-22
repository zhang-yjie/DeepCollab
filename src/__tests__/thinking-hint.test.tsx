// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import App from '../App'
import { sessionStore } from '../store/session'
import { pipelineStore } from '../store/pipeline'
import { messagesStore } from '../store/messages'
import type { ChatMessage } from '../store/messages'

vi.mock('../api', () => ({
  apiFetch: vi.fn(async () => ({ ok: true, json: async () => ({}) })),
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

const CONV = 'conv-thinking'

function mk(over: Partial<ChatMessage>): ChatMessage {
  return { id: 'm1', convId: CONV, role: 'main', content: '', ts: 1, ...over }
}

beforeEach(() => {
  act(() => {
    sessionStore.set({ activeConvId: CONV })
    pipelineStore.set({ running: false, confirm: null })
    messagesStore.set({ byConv: { [CONV]: [] } })
  })
})

afterEach(() => cleanup())

const hint = () => document.querySelector('.msg-thinking-live')

describe('运行期「工作中」兜底占位（按钮为停止且末条消息无任何进度反馈 → 消息列表末尾显示）', () => {
  it('运行中且末条消息已定稿（阶段静默期）→ 消息列表末尾显示「工作中」，输入区不再有兜底占位', () => {
    act(() => {
      pipelineStore.set({ running: true })
      messagesStore.set({ byConv: { [CONV]: [mk({ streaming: false, content: '阶段一输出' })] } })
    })
    render(<App />)
    expect(hint()?.textContent).toContain('工作中')
    expect(hint()).toBe(document.querySelector('.chat-area')?.lastElementChild)
    expect(document.querySelector('.ia-working')).toBeNull()
  })

  it('更早的残留流式消息仍有反馈、末条已定稿 → 末尾仍显示「工作中」（不被往上的残留消息吞掉）', () => {
    act(() => {
      pipelineStore.set({ running: true })
      messagesStore.set({
        byConv: {
          [CONV]: [
            mk({ id: 'm-old', streaming: true, content: '旧输出' }),
            mk({ id: 'm-new', streaming: false, content: '阶段一输出' }),
          ],
        },
      })
    })
    render(<App />)
    expect(hint()?.textContent).toContain('工作中')
  })

  it('消息列表为空且运行中 → 末尾仍显示「工作中」占位', () => {
    act(() => {
      pipelineStore.set({ running: true })
      messagesStore.set({ byConv: { [CONV]: [] } })
    })
    render(<App />)
    expect(hint()?.textContent).toContain('工作中')
  })

  it('流式占位无思考无正文 → 消息内显示「思考中…」，末尾不重复挂占位', () => {
    act(() => {
      pipelineStore.set({ running: true })
      messagesStore.set({ byConv: { [CONV]: [mk({ streaming: true })] } })
    })
    render(<App />)
    expect(document.querySelector('.msg-streaming')?.textContent).toContain('思考中')
    expect(hint()).toBeNull()
  })

  it('流式消息正在输出正文 → 末尾不挂「工作中」占位', () => {
    act(() => {
      pipelineStore.set({ running: true })
      messagesStore.set({ byConv: { [CONV]: [mk({ streaming: true, content: '输出中' })] } })
    })
    render(<App />)
    expect(hint()).toBeNull()
  })

  it('无思考段的流式正文停顿 1.5s → 气泡内显示「等待中…」', () => {
    vi.useFakeTimers()
    try {
      act(() => {
        pipelineStore.set({ running: true })
        messagesStore.set({ byConv: { [CONV]: [mk({ streaming: true, content: '输出中' })] } })
      })
      render(<App />)
      act(() => {
        vi.advanceTimersByTime(1600)
      })
      expect(screen.getByText('等待中…')).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it('流式消息思考中（未闭合思考段）→ 末尾不挂「工作中」占位', () => {
    act(() => {
      pipelineStore.set({ running: true })
      messagesStore.set({
        byConv: { [CONV]: [mk({ streaming: true, flow: [{ kind: 'thinking', segId: 's1', text: '分析中', ts: 1 }] })] },
      })
    })
    render(<App />)
    expect(hint()).toBeNull()
    expect(screen.getByText('思考中…')).toBeTruthy()
  })

  it('已结束思考组 + 末尾空正文段 → 气泡内示「等待中…」，末尾不再同时叠「工作中」', () => {
    act(() => {
      pipelineStore.set({ running: true })
      messagesStore.set({
        byConv: { [CONV]: [mk({
          streaming: true,
          flow: [
            { kind: 'thinking', segId: 's1', text: '思考完', done: true, ts: 1 },
            { kind: 'text', text: '', ts: 2 },
          ],
        })] },
      })
    })
    render(<App />)
    expect(screen.getByText('等待中…')).toBeTruthy()
    expect(hint()).toBeNull()
  })

  it('末条是消息流不渲染的子任务卡片消息 → 回退前一条流式消息判定，末尾不重复挂「工作中」', () => {
    act(() => {
      pipelineStore.set({ running: true })
      messagesStore.set({
        byConv: {
          [CONV]: [
            mk({ id: 'm-live', streaming: true }),
            mk({ id: 'm-card', role: 'subtask', card: 'subtask', cardId: 'task-1' }),
          ],
        },
      })
    })
    render(<App />)
    expect(screen.getByText('思考中…')).toBeTruthy()
    expect(hint()).toBeNull()
  })

  it('仅有子任务卡片消息且运行中 → 仍显示末尾「工作中」兜底', () => {
    act(() => {
      pipelineStore.set({ running: true })
      messagesStore.set({
        byConv: { [CONV]: [mk({ id: 'm-card', role: 'subtask', card: 'subtask', cardId: 'task-1' })] },
      })
    })
    render(<App />)
    expect(hint()?.textContent).toContain('工作中')
  })

  it('running=false → 不显示末尾「工作中」占位', () => {
    act(() => {
      messagesStore.set({ byConv: { [CONV]: [mk({ streaming: false, content: '已结束' })] } })
    })
    render(<App />)
    expect(hint()).toBeNull()
  })
})
