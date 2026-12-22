import { beforeEach, describe, expect, it } from 'vitest'
import {
  appendMessage,
  clearConversationMessages,
  messagesStore,
  prependOlderMessages,
  restoreConversationMessages,
  rollbackBusyChat,
  startStreamingMessage,
  streamingEventToStore,
  trimToLatestWindow,
  windowMessages,
  type ChatMessage,
} from './messages'

function rowsFrom(startId: number, turns: number): ChatMessage[] {
  const rows: ChatMessage[] = []
  let id = startId
  for (let t = 0; t < turns; t++) {
    rows.push({ id: String(id), convId: 'c1', role: 'user', content: `u${id}`, ts: id * 1000 })
    id++
    rows.push({ id: String(id), convId: 'c1', role: 'main', content: `a${id}`, ts: id * 1000 })
    id++
  }
  return rows
}

function backendRows(rows: ChatMessage[]): Array<Record<string, unknown>> {
  return rows.map((m) => ({ id: m.id, role: m.role, content: m.content, ts: m.ts }))
}

function ask(convId: string, text: string, ts: number): void {
  appendMessage(convId, { id: `u-${ts}`, role: 'user', content: text, ts, optimistic: true })
}

function sendAndStream(): number {
  const ts = Date.now()
  ask('c1', '新问题', ts)
  startStreamingMessage('c1')
  streamingEventToStore({ type: 'token', delta: 'AAA', conversation_id: 'c1' })
  return ts
}

describe('optimistic user row window', () => {
  beforeEach(() => {
    clearConversationMessages('c1')
    messagesStore.set({ byConv: {} })
  })

  it('keeps the optimistic user row when a fresh conversation window is restored', () => {
    sendAndStream()
    restoreConversationMessages('c1', [])
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.some((m) => m.role === 'user' && m.content === '新问题')).toBe(true)
    expect(list.filter((m) => m.streaming).length).toBe(1)
  })

  it('dedupes the optimistic row once the backend returns the same user row', () => {
    const ts = sendAndStream()
    restoreConversationMessages('c1', [
      { id: '10', role: 'user', msg_type: 'normal', content: '新问题', ts },
      { id: '11', role: 'assistant', speaker: 'main', content: '回答', ts: ts + 500 },
    ])
    const users = (messagesStore.get().byConv['c1'] ?? []).filter((m) => m.role === 'user')
    expect(users.length).toBe(1)
    expect(users[0].id).toBe('10')
  })

  it('keeps the optimistic user row in memory when paging older history moves the window away', () => {
    messagesStore.set({ byConv: { c1: rowsFrom(100, 7) } })
    sendAndStream()
    prependOlderMessages('c1', backendRows(rowsFrom(1, 6)), 'shift')
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.some((m) => m.content === '新问题')).toBe(true)
    expect(windowMessages('c1').some((m) => m.content === '新问题')).toBe(false)
  })

  it('shows the optimistic user row ahead of the streaming row once the window returns to the tail', () => {
    messagesStore.set({ byConv: { c1: rowsFrom(100, 7) } })
    sendAndStream()
    prependOlderMessages('c1', backendRows(rowsFrom(1, 6)), 'shift')
    trimToLatestWindow('c1')
    const list = windowMessages('c1')
    const users = list.filter((m) => m.content === '新问题')
    expect(users.length).toBe(1)
    const streaming = list.filter((m) => m.streaming)
    expect(streaming.length).toBe(1)
    expect(streaming[0].content).toBe('AAA')
    expect(list.indexOf(users[0])).toBeLessThan(list.indexOf(streaming[0]))
  })

  it('drops the optimistic user row on rollback even after the window moved away', () => {
    messagesStore.set({ byConv: { c1: rowsFrom(100, 7) } })
    sendAndStream()
    prependOlderMessages('c1', backendRows(rowsFrom(1, 6)), 'shift')
    const removed = rollbackBusyChat('c1')
    expect(removed).toContain('新问题')
    trimToLatestWindow('c1')
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.some((m) => m.content === '新问题')).toBe(false)
  })
})
