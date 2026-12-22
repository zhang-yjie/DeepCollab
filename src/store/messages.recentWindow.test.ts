import { beforeEach, describe, expect, it } from 'vitest'
import {
  TURN_KEEP_LIMIT,
  messagesStore,
  prependOlderMessages,
  restoreConversationMessages,
  setConvHasMore,
  startStreamingMessage,
  streamingEventToStore,
  windowTurnCount,
  type ChatMessage,
} from './messages'

const CONV = 'c1'
const CURRENT_USER = 2000
const DRAFT = 2001

function userRow(id: number, content: string): Record<string, unknown> {
  return { id: String(id), role: 'user', content, msg_type: 'normal', speaker: 'user' }
}

function aiRow(id: number, content: string): Record<string, unknown> {
  return { id: String(id), role: 'assistant', content, msg_type: 'normal', speaker: 'main' }
}

function draftRow(id: number, reasoning: string): Record<string, unknown> {
  return {
    id: String(id),
    role: 'assistant',
    content: '',
    msg_type: 'draft',
    speaker: 'main',
    reasoning_content: reasoning,
  }
}

function page(fromTurn: number, toTurn: number): Record<string, unknown>[] {
  const rows: Record<string, unknown>[] = []
  for (let t = fromTurn; t <= toTurn; t++) {
    rows.push(userRow(1000 + t * 10, `u${t}`))
    rows.push(aiRow(1001 + t * 10, `a${t}`))
  }
  return rows
}

function streamingRows(): ChatMessage[] {
  return (messagesStore.get().byConv[CONV] ?? []).filter((m) => m.streaming === true)
}

describe('回到最新（ensureRecentWindow 路径）：流式占位不得重复', () => {
  beforeEach(() => {
    messagesStore.set({ byConv: {} })
  })

  it('上翻到首轮后点回到最新：认领后端草稿行与本地活流不得并存', () => {
    setConvHasMore(CONV, true)
    restoreConversationMessages(CONV, [...page(5, 9), userRow(CURRENT_USER, 'CURRENT')], {})
    startStreamingMessage(CONV, { seg_id: 's1', role: 'main' })
    streamingEventToStore({ type: 'reasoning', delta: 'live-think', seg_id: 's1', conversation_id: CONV })
    expect(streamingRows().length).toBe(1)

    prependOlderMessages(CONV, page(1, 4), 'shift')
    prependOlderMessages(CONV, [userRow(1000, 'u0'), aiRow(1001, 'a0')], 'shift')
    expect(streamingRows().length).toBe(1)
    streamingEventToStore({ type: 'reasoning', delta: '+more', seg_id: 's1', conversation_id: CONV })

    restoreConversationMessages(
      CONV,
      [...page(5, 9), userRow(CURRENT_USER, 'CURRENT'), draftRow(DRAFT, 'draft-think')],
      { adoptDraft: true },
    )
    for (let i = 0; i < 4 && windowTurnCount(CONV) < TURN_KEEP_LIMIT; i++) {
      prependOlderMessages(CONV, page(4, 4), 'fill')
    }

    const rows = messagesStore.get().byConv[CONV] ?? []
    expect(streamingRows().length).toBe(1)
    expect(rows.some((m) => m.id === String(DRAFT))).toBe(false)
  })
})
