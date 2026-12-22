import { afterEach, describe, expect, it } from 'vitest'
import {
  appendMessage,
  appendNewerMessages,
  clearConversationMessages,
  isFollowingLatest,
  messagesStore,
  prependOlderMessages,
  restoreConversationMessages,
  streamingEventToStore,
  TURN_KEEP_LIMIT,
  windowFirstNumericId,
  windowLastNumericId,
  windowMessages,
  windowTurnCount,
} from './messages'

function userRow(id: number, content: string, ts: number): Record<string, unknown> {
  return { id: String(id), role: 'user', content, ts }
}

function asstRow(id: number, content: string, ts: number): Record<string, unknown> {
  return { id: String(id), role: 'assistant', content, ts }
}

function buildTurns(from: number, to: number, baseTs: number): Array<Record<string, unknown>> {
  const rows: Array<Record<string, unknown>> = []
  for (let t = from; t <= to; t++) {
    rows.push(userRow(2 * t - 1, `q${t}`, baseTs + t * 100))
    rows.push(asstRow(2 * t, `a${t}`, baseTs + t * 100 + 50))
  }
  return rows
}

const usedConvs: string[] = []
function convId(name: string): string {
  usedConvs.push(name)
  return name
}

afterEach(() => {
  for (const c of usedConvs.splice(0)) clearConversationMessages(c)
})

describe('messages window', () => {
  it('restore drops local synthetic rows already persisted in db', () => {
    const c = convId('t-dedup')
    const now = Date.now()
    appendMessage(c, { id: 'u-1', role: 'user', content: '这个是变更流程', ts: now - 500 })
    appendMessage(c, { id: 'm-1', role: 'main', content: '', ts: now - 400 })
    restoreConversationMessages(c, [
      userRow(101, '这个是变更流程', now - 1000),
      asstRow(102, '收到', now - 400),
    ])
    const list = messagesStore.get().byConv[c] ?? []
    expect(list.map((m) => m.id)).toEqual(['101', '102'])
    expect(list.filter((m) => m.content === '这个是变更流程')).toHaveLength(1)
  })

  it('stale streaming placeholder no longer blocks 5-turn trim', () => {
    const c = convId('t-stale')
    const now = Date.now()
    restoreConversationMessages(c, buildTurns(1, 7, now - 200000))
    appendMessage(c, { id: 'm-stale', role: 'main', content: 'z1', streaming: true, ts: now - 11 * 60 * 1000 })
    for (let t = 8; t <= 12; t++) {
      appendMessage(c, { id: `u-${t}`, role: 'user', content: `q${t}`, ts: now - 1000 + t })
      appendMessage(c, { id: `m-${t}`, role: 'main', content: `a${t}`, ts: now - 1000 + t })
    }
    const list = messagesStore.get().byConv[c] ?? []
    // 全量列表 append-only：陈旧占位行不再被裁掉
    expect(list.some((m) => m.id === 'm-stale')).toBe(true)
    expect(windowTurnCount(c)).toBe(12)
    // 窗口仍只展示最近 5 轮，陈旧占位行（落在第 7 轮之后）不在窗口内
    const win = windowMessages(c)
    expect(win.some((m) => m.id === 'm-stale')).toBe(false)
    expect(win.filter((m) => m.role === 'user').length).toBe(TURN_KEEP_LIMIT)
    expect(win[0].id).toBe('u-8')
  })

  it('fresh streaming placeholder no longer pins the window and keeps receiving deltas', () => {
    const c = convId('t-live')
    const now = Date.now()
    restoreConversationMessages(c, buildTurns(1, 7, now - 200000))
    appendMessage(c, { id: 'm-live', role: 'main', content: 'z1', streaming: true, ts: now - 3000 })
    for (let t = 8; t <= 12; t++) {
      appendMessage(c, { id: `u-${t}`, role: 'user', content: `q${t}`, ts: now - 1000 + t })
      appendMessage(c, { id: `m-${t}`, role: 'main', content: `a${t}`, ts: now - 1000 + t })
    }
    const list = messagesStore.get().byConv[c] ?? []
    // 全量列表保留流式占位行（append-only），窗口不因它被钉住
    expect(list.some((m) => m.id === 'm-live')).toBe(true)
    expect(windowTurnCount(c)).toBe(12)
    expect(windowMessages(c).filter((m) => m.role === 'user').length).toBe(TURN_KEEP_LIMIT)
    expect(windowMessages(c).some((m) => m.id === 'm-live')).toBe(false)
    streamingEventToStore({ type: 'token', delta: 'Z', conversation_id: c })
    const after = messagesStore.get().byConv[c] ?? []
    // 占位行不再被裁，仍持续接收 delta
    const live = after.find((m) => m.id === 'm-live')
    expect(live).toBeTruthy()
    expect(live!.streaming).toBe(true)
    expect(live!.content).toBe('z1Z')
    expect(after.filter((m) => m.streaming).length).toBe(1)
    expect(windowTurnCount(c)).toBe(12)
    expect(windowMessages(c).filter((m) => m.role === 'user').length).toBe(TURN_KEEP_LIMIT)
  })

  it('prependOlderMessages shift keeps current head turn in window', () => {
    const c = convId('t-shift')
    const now = Date.now()
    restoreConversationMessages(c, buildTurns(3, 10, now - 20000))
    expect(windowMessages(c)[0].id).toBe('11')
    prependOlderMessages(c, buildTurns(1, 2, now - 30000), 'shift')
    const list = messagesStore.get().byConv[c] ?? []
    // 全量列表保留前插的更早轮
    expect(list.some((m) => m.id === '1')).toBe(true)
    expect(windowFirstNumericId(c)).toBe(1)
    // 窗口向更早方向平移一轮：首条变为 t=5 的用户行，原首轮（11）仍在窗口内
    const win = windowMessages(c)
    expect(win[0].id).toBe('9')
    expect(win.some((m) => m.id === '11')).toBe(true)
    expect(win.filter((m) => m.role === 'user').length).toBe(TURN_KEEP_LIMIT)
    expect(windowTurnCount(c)).toBe(10)
    expect(isFollowingLatest(c)).toBe(false)
  })

  it('appendNewerMessages 贴尾态追加更新轮次：窗口收敛到最新 5 轮并持续跟随', () => {
    const c = convId('t-newer')
    const now = Date.now()
    restoreConversationMessages(c, buildTurns(1, 6, now - 20000))
    expect(windowMessages(c)[0].id).toBe('3')
    expect(isFollowingLatest(c)).toBe(true)
    const added = appendNewerMessages(c, buildTurns(7, 9, now - 10000))
    expect(added).toBe(3)
    expect(windowLastNumericId(c)).toBe(18)
    const win1 = windowMessages(c)
    expect(win1.filter((m) => m.role === 'user').length).toBe(TURN_KEEP_LIMIT)
    expect(win1[0].id).toBe('9')
    expect(win1[win1.length - 1].id).toBe('18')
    expect(windowTurnCount(c)).toBe(9)
    expect(isFollowingLatest(c)).toBe(true)
    appendNewerMessages(c, buildTurns(10, 10, now - 5000))
    expect(windowLastNumericId(c)).toBe(20)
    const win2 = windowMessages(c)
    expect(win2.filter((m) => m.role === 'user').length).toBe(TURN_KEEP_LIMIT)
    expect(win2[0].id).toBe('11')
    expect(win2[win2.length - 1].id).toBe('20')
    // 全量列表 append-only：最早的轮仍保留在列表中
    expect((messagesStore.get().byConv[c] ?? []).some((m) => m.id === '1')).toBe(true)
    expect(windowTurnCount(c)).toBe(10)
    expect(isFollowingLatest(c)).toBe(true)
  })
})
