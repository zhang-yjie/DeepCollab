import { describe, expect, it } from 'vitest'
import { lastRenderedMessage } from '../lib/msgActivity'
import type { ChatMessage } from '../store/messages'

function mk(over: Partial<ChatMessage>): ChatMessage {
  return { id: 'm1', convId: 'c1', role: 'main', content: '', ts: 1, ...over }
}

describe('lastRenderedMessage（末条为消息流不渲染的子任务卡片时回退取可见消息）', () => {
  it('末条是子任务卡片消息 → 回退取前一条可渲染消息', () => {
    expect(
      lastRenderedMessage([
        mk({ id: 'm-live', streaming: true, content: '输出中' }),
        mk({ id: 'm-card', role: 'subtask', card: 'subtask', cardId: 't1' }),
      ])?.id,
    ).toBe('m-live')
  })

  it('全部是不可渲染卡片 → undefined（末尾兜底占位照常显示）', () => {
    expect(lastRenderedMessage([mk({ id: 'm-card', card: 'subtask' })])).toBeUndefined()
  })

  it('空列表 → undefined', () => {
    expect(lastRenderedMessage([])).toBeUndefined()
  })

  it('末条可渲染 → 原样返回该条', () => {
    expect(
      lastRenderedMessage([
        mk({ id: 'm-card', card: 'subtask' }),
        mk({ id: 'm-text', content: '正文' }),
      ])?.id,
    ).toBe('m-text')
  })
})

