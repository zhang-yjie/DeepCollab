import { beforeEach, describe, expect, it } from 'vitest'
import {
  doneEventToStore,
  mergeAroundMessages,
  messagesStore,
  prependOlderMessages,
  restoreConversationMessages,
  startStreamingMessage,
  streamingEventToStore,
  trimToLatestWindow,
  windowMessages,
  type ChatMessage,
} from './messages'

function turnRows(turns: number): ChatMessage[] {
  const rows: ChatMessage[] = []
  let id = 1
  for (let t = 0; t < turns; t++) {
    rows.push({ id: String(id++), convId: 'c1', role: 'user', content: `u${t + 1}`, ts: id * 1000 })
    rows.push({ id: String(id++), convId: 'c1', role: 'main', content: `a${t + 1}`, ts: id * 1000 })
  }
  return rows
}

function backendRows(rows: ChatMessage[]): Array<Record<string, unknown>> {
  return rows.map((m) => ({ id: m.id, role: m.role, content: m.content, ts: m.ts }))
}

function anchorAt(targetId: string, seedIds: string[]): void {
  mergeAroundMessages(
    'c1',
    seedIds.map((id) => ({ id, role: 'user', content: `seed${id}`, ts: 1 })),
    targetId,
  )
}

describe('streaming row stash', () => {
  beforeEach(() => {
    messagesStore.set({ byConv: {} })
  })

  it('keeps the out-of-window streaming row and merges it back with full content', () => {
    messagesStore.set({ byConv: { c1: turnRows(12) } })
    startStreamingMessage('c1')
    streamingEventToStore({ type: 'token', delta: 'AAA', conversation_id: 'c1' })
    let list = messagesStore.get().byConv['c1'] ?? []
    expect(list.filter((m) => m.streaming).length).toBe(1)
    expect(list[list.length - 1].content).toBe('AAA')

    anchorAt('3', ['25', '26'])
    list = messagesStore.get().byConv['c1'] ?? []
    // 窗口平移到更早位置不再裁剪合成行：全量列表仍保留（数据不丢），只是暂不在窗口内
    expect(list.filter((m) => m.streaming).length).toBe(1)
    expect(windowMessages('c1').some((m) => m.streaming)).toBe(false)

    streamingEventToStore({ type: 'token', delta: 'BBB', conversation_id: 'c1' })
    list = messagesStore.get().byConv['c1'] ?? []
    expect(list.filter((m) => m.streaming).length).toBe(1)
    expect(list.some((m) => m.content === 'AAABBB')).toBe(true)

    trimToLatestWindow('c1')
    list = messagesStore.get().byConv['c1'] ?? []
    const streaming = list.filter((m) => m.streaming)
    expect(streaming.length).toBe(1)
    expect(streaming[0].content).toBe('AAABBB')
    const live = list.findIndex((m) => m.id === streaming[0].id)
    expect(list[live - 1].id).toBe('24')
    expect(list[live + 1].id).toBe('25')

    // 窗口回到末尾后合成行重新可见，且只有一行（不重复）
    const win = windowMessages('c1')
    expect(win.filter((m) => m.streaming).length).toBe(1)
  })

  it('drops the synthesized row when the same answer is loaded from the backend', () => {
    const rows = turnRows(12)
    messagesStore.set({ byConv: { c1: rows } })
    startStreamingMessage('c1')
    streamingEventToStore({ type: 'token', delta: 'AAABBB', conversation_id: 'c1' })
    anchorAt('15', ['25', '26'])
    doneEventToStore({ type: 'done', content: 'AAABBB', conversation_id: 'c1' })

    let list = messagesStore.get().byConv['c1'] ?? []
    expect(list.some((m) => m.streaming)).toBe(false)
    // done 定稿后合成行留在内存（未被窗口裁剪），等待后端数字行认领
    expect(list.filter((m) => m.content === 'AAABBB').length).toBe(1)

    const backend = [...backendRows(rows), { id: '27', role: 'assistant', speaker: 'main', content: 'AAABBB', ts: Date.now() }]
    restoreConversationMessages('c1', backend)
    list = messagesStore.get().byConv['c1'] ?? []
    // 后端数字行按内容 + 时间认领合成行：同内容只保留后端数字行一行
    expect(list.filter((m) => m.content === 'AAABBB').length).toBe(1)
    expect(list[list.length - 1].id).toBe('27')
  })

  it('caps the anchored window at five turns while paging older rows', () => {
    const rows = turnRows(20)
    // 首屏只加载最后 10 轮（ids 21..40）
    messagesStore.set({ byConv: { c1: rows.slice(20) } })
    const older = backendRows(rows.filter((m) => Number(m.id) <= 26))
    mergeAroundMessages('c1', older.filter((r) => Number(r.id) >= 21), '31')

    let win = windowMessages('c1')
    expect(messagesStore.get().byConv['c1'].filter((m) => m.role === 'user').length).toBe(10)
    expect(win.filter((m) => m.role === 'user').length).toBe(5)
    expect(win[0].id).toBe('31')

    // 前插 10 轮更早的行：全量不丢、无重复，窗口向更早方向平移一轮且恒为 5 轮
    expect(prependOlderMessages('c1', older, 'shift')).toBe(10)
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.filter((m) => m.role === 'user').length).toBe(20)
    expect(new Set(list.map((m) => m.id)).size).toBe(list.length)
    expect(list[list.length - 1].id).toBe('40')
    win = windowMessages('c1')
    expect(win.filter((m) => m.role === 'user').length).toBe(5)
    expect(win[0].id).toBe('29')

    // 重复投递已存在的行：不新增、窗口不动
    const before = win.map((m) => m.id)
    expect(prependOlderMessages('c1', older, 'shift')).toBe(0)
    expect(messagesStore.get().byConv['c1'].filter((m) => m.role === 'user').length).toBe(20)
    expect(windowMessages('c1').map((m) => m.id)).toEqual(before)
  })
})
