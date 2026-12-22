import { beforeEach, describe, expect, it } from 'vitest'
import {
  doneEventToStore,
  messagesStore,
  prependOlderMessages,
  restoreConversationMessages,
  restoreLatestWindow,
  startStreamingMessage,
  streamingEventToStore,
  type ChatMessage,
} from './messages'

const now = Date.now()

function userRow(id: number, content = 'USER'): Record<string, unknown> {
  return { id: String(id), role: 'user', content, msg_type: 'normal', speaker: 'user' }
}

function draftRow(id: number, reasoning = 'think-so-far'): Record<string, unknown> {
  return {
    id: String(id),
    role: 'assistant',
    content: '',
    msg_type: 'draft',
    speaker: 'worker',
    reasoning_content: reasoning,
  }
}

function history(count = 3): ChatMessage[] {
  const list: ChatMessage[] = []
  for (let t = 0; t < count; t++) {
    list.push({ id: String(6000 + t * 2), convId: 'c1', role: 'user', content: `u${t}`, ts: now })
    list.push({ id: String(6001 + t * 2), convId: 'c1', role: 'main', content: `a${t}`, ts: now })
  }
  return list
}

function pendingTurn(): ChatMessage[] {
  return [...history(), { id: '7000', convId: 'c1', role: 'user', content: 'USER', ts: now }]
}

function liveRow(): ChatMessage {
  return {
    id: 'm-live',
    convId: 'c1',
    role: 'worker',
    content: '',
    streaming: true,
    flow: [{ kind: 'thinking', segId: 's1', role: 'worker', text: 'live-think', ts: now }],
    ts: now,
  }
}

describe('后端在途草稿行（msg_type=draft）的恢复语义', () => {
  beforeEach(() => {
    messagesStore.set({ byConv: {} })
  })

  it('turn 运行中且无本地活流 → 认领为本轮流式行，不出现冻结快照', () => {
    messagesStore.set({ byConv: { c1: pendingTurn() } })
    restoreConversationMessages('c1', [userRow(7000), draftRow(7001)], { adoptDraft: true })
    const list = messagesStore.get().byConv['c1'] ?? []
    const adopted = list.filter((m) => m.id === '7001')
    expect(adopted.length).toBe(1)
    expect(adopted[0].streaming).toBe(true)
    expect(adopted[0].thinking).toBeUndefined()
    expect(adopted[0].flow?.length).toBe(1)
    expect(adopted[0].flow?.[0].text).toBe('think-so-far')
    expect(list.indexOf(adopted[0])).toBeGreaterThan(list.findIndex((m) => m.id === '7000'))
    expect(list.filter((m) => m.streaming).length).toBe(1)
  })

  it('已有本地活流 → 丢弃草稿行，保留活流唯一', () => {
    messagesStore.set({ byConv: { c1: [...pendingTurn(), liveRow()] } })
    restoreConversationMessages('c1', [userRow(7000), draftRow(7001)], { adoptDraft: true })
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.some((m) => m.id === '7001')).toBe(false)
    const streaming = list.filter((m) => m.streaming)
    expect(streaming.length).toBe(1)
    expect(streaming[0].id).toBe('m-live')
  })

  it('未开启认领（turn 已结束）→ 丢弃草稿行', () => {
    messagesStore.set({ byConv: { c1: pendingTurn() } })
    restoreConversationMessages('c1', [userRow(7000), draftRow(7001)])
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.some((m) => m.id === '7001')).toBe(false)
    expect(list.some((m) => m.streaming)).toBe(false)
  })

  it('restoreLatestWindow 同样按 opt 认领草稿行', () => {
    messagesStore.set({ byConv: { c1: pendingTurn() } })
    restoreLatestWindow('c1', [userRow(7000), draftRow(7001)], { adoptDraft: true })
    const list = messagesStore.get().byConv['c1'] ?? []
    const adopted = list.filter((m) => m.id === '7001')
    expect(adopted.length).toBe(1)
    expect(adopted[0].streaming).toBe(true)
    expect(list.filter((m) => m.streaming).length).toBe(1)
  })

  it('认领行收到首个 reasoning 增量 → 接管后端 segId，思考段仍为一段', () => {
    messagesStore.set({ byConv: { c1: pendingTurn() } })
    restoreConversationMessages('c1', [userRow(7000), draftRow(7001)], { adoptDraft: true })
    streamingEventToStore({ type: 'reasoning', delta: '+more', seg_id: 's9', conversation_id: 'c1' })
    const list = messagesStore.get().byConv['c1'] ?? []
    const row = list.find((m) => m.id === '7001')
    expect(row?.flow?.length).toBe(1)
    expect(row?.flow?.[0].segId).toBe('s9')
    expect(row?.flow?.[0].text).toBe('think-so-far+more')
  })

  it('认领行收到 reasoning_start 后再收 reasoning → 仍是同一段', () => {
    messagesStore.set({ byConv: { c1: pendingTurn() } })
    restoreConversationMessages('c1', [userRow(7000), draftRow(7001)], { adoptDraft: true })
    startStreamingMessage('c1', { seg_id: 's1', role: 'worker' })
    streamingEventToStore({ type: 'reasoning', delta: '+more', seg_id: 's1', conversation_id: 'c1' })
    const list = messagesStore.get().byConv['c1'] ?? []
    const row = list.find((m) => m.id === '7001')
    expect(row?.flow?.length).toBe(1)
    expect(row?.flow?.[0].segId).toBe('s1')
    expect(row?.flow?.[0].text).toBe('think-so-far+more')
    expect(list.filter((m) => m.id !== '7001' && m.role !== 'user').length).toBe(history().filter((m) => m.role !== 'user').length)
  })

  it('认领行收到 token 增量 → 正文落在该行，不新建流式占位', () => {
    messagesStore.set({ byConv: { c1: pendingTurn() } })
    restoreConversationMessages('c1', [userRow(7000), draftRow(7001)], { adoptDraft: true })
    const before = messagesStore.get().byConv['c1']?.length ?? 0
    streamingEventToStore({ type: 'token', delta: 'hello', conversation_id: 'c1' })
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.length).toBe(before)
    const row = list.find((m) => m.id === '7001')
    expect(row?.content).toBe('hello')
    expect(list.filter((m) => m.streaming).length).toBe(1)
  })

  it('认领行收到 done → 原位定稿，不残留占位', () => {
    messagesStore.set({ byConv: { c1: pendingTurn() } })
    restoreConversationMessages('c1', [userRow(7000), draftRow(7001)], { adoptDraft: true })
    streamingEventToStore({ type: 'token', delta: 'hello', conversation_id: 'c1' })
    doneEventToStore({ type: 'done', content: 'final', speaker: 'worker', conversation_id: 'c1' })
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.some((m) => m.streaming)).toBe(false)
    const row = list.filter((m) => m.id === '7001')
    expect(row.length).toBe(1)
    expect(row[0].content).toBe('final')
  })

  it('上翻分页不引入草稿行', () => {
    messagesStore.set({ byConv: { c1: pendingTurn() } })
    prependOlderMessages('c1', [userRow(6998, 'older'), draftRow(6999)], 'shift')
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.some((m) => m.id === '6999')).toBe(false)
    expect(list.some((m) => m.id === '6998')).toBe(true)
  })
})
