// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MessageItem } from '../components/MessageItem'
import { messagesStore, type ChatMessage, type ToolProgress } from '../store/messages'
import { sessionStore } from '../store/session'
import { subtasksStore } from '../store/subtasks'

function mk(over: Partial<ChatMessage>): ChatMessage {
  return { id: 'm1', convId: 'c1', role: 'main', content: '', ts: Date.now(), ...over }
}

function prog(over: Partial<ToolProgress> = {}): ToolProgress {
  return { elapsedS: 125, lastOutputAgoS: 125, lines: 2, warn: '', warnAgoS: 0, ...over }
}

const baseProps = {
  copiedId: null as string | null,
  onCopy: () => {},
  onOpenDrawer: () => {},
}

const stalledMsg = () =>
  mk({
    streaming: true,
    flow: [{ kind: 'thinking', segId: 's1', role: 'main', text: '正在排查', done: true, ts: 1 }],
    tools: [
      {
        id: 't1',
        name: 'command',
        status: 'running',
        ts: Date.now() - 125000,
        progress: prog({ warn: 'stalled', lastOutputAgoS: 125 }),
      },
    ],
  })

beforeEach(() => {
  messagesStore.set({ byConv: {} })
  subtasksStore.set({ byId: {}, order: [] })
  sessionStore.set({ activeConvId: 'c1', activeThinkingSegIds: [], liveThinkingJumpSeq: 0, flowCollapsed: false })
})

afterEach(() => cleanup())

describe('工具卡住告警的停止按钮', () => {
  it('告警文案不再写「可点停止」，改为独立的停止按钮', () => {
    render(<MessageItem m={stalledMsg()} {...baseProps} onStopTool={() => {}} />)

    expect(screen.getByText(/工具调用中 · command · 2m5s/)).toBeTruthy()
    expect(screen.queryByText(/疑似卡住/)).toBeNull()
    expect(screen.queryByText(/可点停止/)).toBeNull()
    expect(screen.getByRole('button', { name: '停止' })).toBeTruthy()
  })

  it('点击停止只回调 onStopTool，不跳转思考', () => {
    const onStopTool = vi.fn()
    render(<MessageItem m={stalledMsg()} {...baseProps} onStopTool={onStopTool} />)

    fireEvent.click(screen.getByRole('button', { name: '停止' }))

    expect(onStopTool).toHaveBeenCalledTimes(1)
    expect(onStopTool).toHaveBeenCalledWith('t1')
    expect(sessionStore.get().liveThinkingJumpSeq).toBe(0)
    expect(sessionStore.get().activeThinkingSegIds).toEqual([])
  })

  it('点击后按钮变为已请求停止并禁用，避免重复下发', () => {
    const onStopTool = vi.fn()
    render(<MessageItem m={stalledMsg()} {...baseProps} onStopTool={onStopTool} />)

    fireEvent.click(screen.getByRole('button', { name: '停止' }))
    const sent = screen.getByRole('button', { name: '已请求停止' }) as HTMLButtonElement

    expect(sent.disabled).toBe(true)
    fireEvent.click(sent)
    expect(onStopTool).toHaveBeenCalledTimes(1)
  })

  it('未提供 onStopTool 时不渲染停止按钮（向后兼容）', () => {
    render(<MessageItem m={stalledMsg()} {...baseProps} />)

    expect(screen.queryByRole('button', { name: '停止' })).toBeNull()
  })
})

describe('停止按钮 20s 门槛', () => {
  it('工具运行不足 20s 时不渲染停止按钮', () => {
    render(<MessageItem
      m={mk({
        streaming: true,
        tools: [{ id: 't1', name: 'command', status: 'running', ts: Date.now() - 5000 }],
      })}
      {...baseProps}
      onStopTool={() => {}}
    />)

    expect(screen.queryByRole('button', { name: '停止' })).toBeNull()
  })

  it('工具运行满 20s 即显示停止按钮，不依赖告警进度', () => {
    render(<MessageItem
      m={mk({
        streaming: true,
        tools: [{ id: 't1', name: 'web_fetch', status: 'running', ts: Date.now() - 25000 }],
      })}
      {...baseProps}
      onStopTool={() => {}}
    />)

    expect(screen.getByRole('button', { name: '停止' })).toBeTruthy()
  })
})
