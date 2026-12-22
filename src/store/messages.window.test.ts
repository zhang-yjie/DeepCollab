import { beforeEach, describe, expect, it } from 'vitest'
import { messagesStore, trimToLatestWindow, windowMessages, type ChatMessage } from './messages'

function row(id: number, role: ChatMessage['role']): ChatMessage {
  return { id: String(id), convId: 'c1', role, content: `m${id}`, ts: id }
}

describe('conversation window bounds', () => {
  beforeEach(() => {
    messagesStore.set({ byConv: {} })
  })

  it('keeps only the tail rows when the conversation has no user row', () => {
    messagesStore.set({ byConv: { c1: Array.from({ length: 12 }, (_, i) => row(i + 1, 'main')) } })
    trimToLatestWindow('c1')
    const kept = messagesStore.get().byConv['c1'] ?? []
    // 全量列表 append-only：不再裁剪
    expect(kept.length).toBe(12)
    expect(kept[0].id).toBe('1')
    expect(kept[kept.length - 1].id).toBe('12')
    // 无 user 行时没有轮边界，窗口即全量
    const win = windowMessages('c1')
    expect(win.length).toBe(12)
    expect(win[0].id).toBe('1')
    expect(win[win.length - 1].id).toBe('12')
  })

  it('leaves a short conversation without user rows untouched', () => {
    messagesStore.set({ byConv: { c1: Array.from({ length: 6 }, (_, i) => row(i + 1, 'main')) } })
    trimToLatestWindow('c1')
    const kept = messagesStore.get().byConv['c1'] ?? []
    expect(kept.length).toBe(6)
    expect(kept[0].id).toBe('1')
    expect(windowMessages('c1').length).toBe(6)
  })

  it('still keeps the last five turns when user rows exist', () => {
    const rows: ChatMessage[] = []
    let id = 1
    for (let t = 0; t < 6; t++) {
      rows.push(row(id++, 'user'))
      rows.push(row(id++, 'main'))
    }
    messagesStore.set({ byConv: { c1: rows } })
    trimToLatestWindow('c1')
    const kept = messagesStore.get().byConv['c1'] ?? []
    // 全量保留 6 轮
    expect(kept.length).toBe(12)
    expect(kept.filter((m) => m.role === 'user').length).toBe(6)
    // 窗口只展示最近 5 轮
    const win = windowMessages('c1')
    expect(win.length).toBe(10)
    expect(win.filter((m) => m.role === 'user').length).toBe(5)
    expect(win[0].id).toBe('3')
  })
})
