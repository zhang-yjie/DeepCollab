// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { MessageItem } from '../components/MessageItem'
import { ToolCalls } from '../components/ToolCallRow'
import type { ChatMessage, ToolProgress } from '../store/messages'
import { messagesStore, toolEventToStore, toolProgressToStore } from '../store/messages'
import { subtasksStore } from '../store/subtasks'

function mk(over: Partial<ChatMessage>): ChatMessage {
  return { id: 'm1', convId: 'c1', role: 'main', content: '', ts: Date.now(), ...over }
}

function prog(over: Partial<ToolProgress> = {}): ToolProgress {
  return { elapsedS: 5, lastOutputAgoS: 3, lines: 40, warn: '', warnAgoS: 0, ...over }
}

const baseProps = {
  copiedId: null as string | null,
  onCopy: () => {},
  onOpenDrawer: () => {},
}

beforeEach(() => {
  messagesStore.set({ byConv: {} })
  subtasksStore.set({ byId: {}, order: [] })
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('tool_progress 事件写入 store', () => {
  it('按 tool_call_id 更新对应工具进度', () => {
    toolEventToStore({
      type: 'tool_event', name: 'command', status: 'running',
      tool_call_id: 't1', conversation_id: 'c1',
    })
    toolProgressToStore({
      type: 'tool_progress', conversation_id: 'c1', tool_call_id: 't1',
      elapsed_s: 12, last_output_ago_s: 3, lines: 40, warn: '', warn_ago_s: 0,
    })
    const tool = messagesStore.get().byConv['c1'][0].tools?.[0]
    expect(tool?.progress?.elapsedS).toBe(12)
    expect(tool?.progress?.lastOutputAgoS).toBe(3)
    expect(tool?.progress?.lines).toBe(40)
  })

  it('tool_call_id 缺失时回退到最近一个 running 工具', () => {
    toolEventToStore({
      type: 'tool_event', name: 'command', status: 'running',
      tool_call_id: 't1', conversation_id: 'c1',
    })
    toolProgressToStore({
      type: 'tool_progress', conversation_id: 'c1',
      elapsed_s: 8, last_output_ago_s: 2, lines: 9, warn: 'idle', warn_ago_s: 8,
    })
    const tool = messagesStore.get().byConv['c1'][0].tools?.[0]
    expect(tool?.progress?.warn).toBe('idle')
    expect(tool?.progress?.elapsedS).toBe(8)
  })

  it('工具已完成时忽略迟到的进度事件', () => {
    toolEventToStore({
      type: 'tool_event', name: 'command', status: 'done',
      tool_call_id: 't1', conversation_id: 'c1',
    })
    toolProgressToStore({
      type: 'tool_progress', conversation_id: 'c1', tool_call_id: 't1',
      elapsed_s: 30, last_output_ago_s: 1, lines: 99,
    })
    const tool = messagesStore.get().byConv['c1'][0].tools?.[0]
    expect(tool?.progress).toBeUndefined()
  })

  it('无会话 id 或类型不符时不做任何写入', () => {
    toolEventToStore({
      type: 'tool_event', name: 'command', status: 'running',
      tool_call_id: 't1', conversation_id: 'c1',
    })
    toolProgressToStore({ type: 'tool_progress', tool_call_id: 't1', elapsed_s: 5 })
    toolProgressToStore({
      type: 'tool_event', conversation_id: 'c1', tool_call_id: 't1', elapsed_s: 5,
    })
    const tool = messagesStore.get().byConv['c1'][0].tools?.[0]
    expect(tool?.progress).toBeUndefined()
  })

  it('崩溃恢复心跳（同 id running 事件）保留原参数并更新提示文案', () => {
    toolEventToStore({
      type: 'tool_event', name: 'command', status: 'running',
      tool_call_id: 't1', conversation_id: 'c1',
      arguments: { command: 'pytest -q' },
    })
    toolEventToStore({
      type: 'tool_event', name: 'command', status: 'running',
      tool_call_id: 't1', conversation_id: 'c1',
      message: '崩溃恢复：重发 command 中，已运行 37s',
    })
    const tool = messagesStore.get().byConv['c1'][0].tools?.[0]
    expect(tool?.arguments?.command).toBe('pytest -q')
    expect(tool?.message).toContain('崩溃恢复')
  })
})

describe('MessageItem 工具进度文案', () => {
  it('运行中带进度 → 只显示已运行时长，不拼进度后缀', () => {
    vi.useFakeTimers()
    render(<MessageItem
      m={mk({
        streaming: true,
        tools: [{ id: 't1', name: 'command', status: 'running', ts: Date.now() - 5000, progress: prog() }],
      })}
      {...baseProps}
    />)
    expect(screen.getByText(/工具调用中 · command · 5s/)).toBeTruthy()
    expect(screen.queryByText(/最近输出/)).toBeNull()
  })

  it('疑似卡死告警 → 不拼告警后缀，仍提供停止按钮', () => {
    vi.useFakeTimers()
    render(<MessageItem
      m={mk({
        streaming: true,
        tools: [{
          id: 't1', name: 'command', status: 'running', ts: Date.now() - 130000,
          progress: prog({ elapsedS: 130, lastOutputAgoS: 128, lines: 1, warn: 'idle', warnAgoS: 8 }),
        }],
      })}
      {...baseProps}
      onStopTool={() => {}}
    />)
    expect(screen.getByText(/工具调用中 · command · 2m10s/)).toBeTruthy()
    expect(screen.queryByText(/疑似卡住/)).toBeNull()
    expect(screen.queryByText(/可点停止/)).toBeNull()
    expect(screen.getByRole('button', { name: '停止' })).toBeTruthy()
  })

  it('无进度事件时保持原有时长文案（兼容旧后端）', () => {
    vi.useFakeTimers()
    render(<MessageItem
      m={mk({
        streaming: true,
        tools: [{ id: 't1', name: 'command', status: 'running', ts: Date.now() - 5000 }],
      })}
      {...baseProps}
    />)
    expect(screen.getByText(/工具调用中 · command · 5s/)).toBeTruthy()
  })
})

describe('ToolCallRow 进度徽标', () => {
  it('运行中带进度 → 显示已运行与行数', () => {
    render(<ToolCalls tools={[{
      id: 't1', name: 'command', status: 'running', ts: Date.now(), progress: prog(),
    }]} />)
    expect(screen.getByText('5s · 40 行')).toBeTruthy()
  })

  it('告警态 → 显示告警徽标而非行数', () => {
    render(<ToolCalls tools={[{
      id: 't1', name: 'command', status: 'running', ts: Date.now(),
      progress: prog({ warn: 'stagnant', lastOutputAgoS: 95, lines: 2 }),
    }]} />)
    expect(screen.getByText('进展缓慢 1m35s')).toBeTruthy()
  })
})
