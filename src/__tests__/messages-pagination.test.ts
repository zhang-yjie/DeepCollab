// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from 'vitest'
import {
  TURN_KEEP_LIMIT,
  appendMessage,
  appendNewerMessages,
  clearConversationMessages,
  getConvHasMore,
  isConvAnchored,
  isFollowingLatest,
  mergeAroundMessages,
  messagesStore,
  numericMsgId,
  prependOlderMessages,
  restoreConversationMessages,
  setConvHasMore,
  trimToLatestWindow,
  windowFirstNumericId,
  windowMessages,
  windowTurnCount,
  type ChatMessage,
} from '../store/messages'

const row = (id: number) => ({ id, role: 'user', content: `m${id}`, msg_type: 'normal', source: 'direct', speaker: 'user' })

const rows = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => row(from + i))

const seq = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => String(from + i))

const ids = (convId: string) => windowMessages(convId).map((m) => m.id)

const userCount = (convId: string) => windowMessages(convId).filter((m) => m.role === 'user').length

beforeEach(() => {
  messagesStore.set({ byConv: {} })
  clearConversationMessages('c1')
})

describe('restoreConversationMessages（最近 5 轮窗口）', () => {
  it('首屏一页 10 条（10 轮）→ 窗口恰为最近 5 轮，更早轮卸载且可向上分页', () => {
    restoreConversationMessages('c1', rows(11, 20))
    expect(ids('c1')).toEqual(seq(16, 20))
    expect(windowTurnCount('c1')).toBe(10)
    expect(userCount('c1')).toBe(TURN_KEEP_LIMIT)
    expect(getConvHasMore('c1')).toBe(true)
    expect(isFollowingLatest('c1')).toBe(true)
  })

  it('全量补拉（重连 replay_gap）按 id 归并后仍取最近 5 轮', () => {
    restoreConversationMessages('c1', rows(11, 20))
    restoreConversationMessages('c1', rows(1, 20))
    expect(ids('c1')).toEqual(seq(16, 20))
  })

  it('不足 5 轮时保留全部已加载轮次', () => {
    restoreConversationMessages('c1', rows(1, 3))
    expect(ids('c1')).toEqual(seq(1, 3))
    expect(windowTurnCount('c1')).toBe(3)
  })

  it('本地合成 id 行随其前驱保留，裁剪不腰斩', () => {
    restoreConversationMessages('c1', rows(16, 20))
    appendMessage('c1', { id: 'm-123-abc', role: 'main', content: '实时输出', ts: 0 })
    restoreConversationMessages('c1', rows(1, 20))
    expect(ids('c1')).toEqual([...seq(16, 20), 'm-123-abc'])
  })
})

describe('prependOlderMessages（上翻：窗口向上扩展）', () => {
  it('上翻投递已加载的页：不新增行、窗口不动且仍跟随最新', () => {
    restoreConversationMessages('c1', rows(11, 20))
    expect(prependOlderMessages('c1', rows(11, 15))).toBe(0)
    expect(ids('c1')).toEqual(seq(16, 20))
    expect(userCount('c1')).toBe(TURN_KEEP_LIMIT)
    expect(isFollowingLatest('c1')).toBe(true)
  })

  it('连续上翻逐页前移，窗口恒为 5 轮不累积', () => {
    restoreConversationMessages('c1', rows(11, 20))
    expect(prependOlderMessages('c1', rows(6, 15))).toBe(5)
    expect(prependOlderMessages('c1', rows(1, 10))).toBe(5)
    expect(ids('c1')).toEqual(seq(14, 18))
    expect(userCount('c1')).toBe(TURN_KEEP_LIMIT)
  })

  it('投递页与窗口不连续（跳页）时窗口向更早方向平移一轮，恒为 5 轮', () => {
    restoreConversationMessages('c1', rows(11, 20))
    expect(prependOlderMessages('c1', rows(1, 10))).toBe(10)
    expect(ids('c1')).toEqual(seq(15, 19))
    expect(userCount('c1')).toBe(TURN_KEEP_LIMIT)
  })

  it('已加载 id 重复投递：不重复插入且窗口不动', () => {
    restoreConversationMessages('c1', rows(11, 20))
    expect(prependOlderMessages('c1', rows(11, 15))).toBe(0)
    expect(ids('c1')).toEqual(seq(16, 20))
    expect(prependOlderMessages('c1', rows(12, 14))).toBe(0)
    expect(ids('c1')).toEqual(seq(16, 20))
    expect(userCount('c1')).toBe(TURN_KEEP_LIMIT)
  })

  it('summary 行不入列', () => {
    restoreConversationMessages('c1', [row(11)])
    prependOlderMessages('c1', [{ ...row(10), msg_type: 'summary' }])
    expect(ids('c1')).toEqual(['11'])
  })

  it('空页时窗口不动且不误标可向上分页', () => {
    restoreConversationMessages('c1', rows(1, 5))
    setConvHasMore('c1', false)
    prependOlderMessages('c1', [])
    expect(ids('c1')).toEqual(seq(1, 5))
    expect(getConvHasMore('c1')).toBe(false)
  })
})

describe('prependOlderMessages fill（补齐：尾部不动）', () => {
  it('向更早扩展且窗口尾部不变，凑满 5 轮即止', () => {
    restoreConversationMessages('c1', rows(29, 30))
    expect(userCount('c1')).toBe(2)
    prependOlderMessages('c1', rows(27, 28), 'fill')
    expect(ids('c1')).toEqual(seq(27, 30))
    prependOlderMessages('c1', rows(25, 26), 'fill')
    expect(ids('c1')).toEqual(seq(26, 30))
    expect(userCount('c1')).toBe(TURN_KEEP_LIMIT)
  })
})

describe('跟随态与回到最新', () => {
  it('上翻后新消息写入不改变窗口阅读位置（窗口首条不动）', () => {
    restoreConversationMessages('c1', rows(11, 20))
    prependOlderMessages('c1', rows(1, 10))
    expect(ids('c1')).toEqual(seq(15, 19))
    appendMessage('c1', { id: '21', role: 'user', content: '新提问', ts: 1 })
    expect(ids('c1')).toEqual(seq(15, 19))
  })

  it('trimToLatestWindow 回到最近 5 轮并恢复跟随', () => {
    restoreConversationMessages('c1', rows(11, 20))
    prependOlderMessages('c1', rows(1, 10))
    appendMessage('c1', { id: '21', role: 'user', content: '新提问', ts: 1 })
    trimToLatestWindow('c1')
    expect(ids('c1')).toEqual(seq(17, 21))
    expect(isFollowingLatest('c1')).toBe(true)
  })

  it('跟随态下新增轮次即时收敛，窗口不多留', () => {
    restoreConversationMessages('c1', rows(11, 20))
    appendMessage('c1', { id: '21', role: 'user', content: 'q21', ts: 1 })
    expect(ids('c1')).toEqual(seq(17, 21))
    expect(userCount('c1')).toBe(TURN_KEEP_LIMIT)
  })
})

describe('mergeAroundMessages（定位）', () => {
  it('不传目标：只合并数据，窗口保持跟随最新', () => {
    restoreConversationMessages('c1', rows(91, 100))
    mergeAroundMessages('c1', rows(45, 55))
    expect(ids('c1')).toEqual(seq(96, 100))
    expect(messagesStore.get().byConv['c1'].some((m) => m.id === '45')).toBe(true)
  })

  it('合成 id 行（引导/流式占位）中间插入时不被重排', () => {
    restoreConversationMessages('c1', rows(1, 5))
    const byConv = messagesStore.get().byConv
    const existing = byConv['c1'] ?? []
    const steer: ChatMessage = { id: 'steer-9-x', convId: 'c1', role: 'system', content: '引导', ts: 0 }
    messagesStore.set({ byConv: { ...byConv, c1: [...existing.slice(0, 3), steer, ...existing.slice(3)] } })
    mergeAroundMessages('c1', [row(6)])
    expect(ids('c1')).toEqual(['2', '3', 'steer-9-x', '4', '5', '6'])
  })

  it('目标偏旧：目标作为窗口首轮，其后保留 4 轮', () => {
    restoreConversationMessages('c1', rows(91, 100))
    mergeAroundMessages('c1', rows(45, 55), '50')
    expect(ids('c1')).toEqual(seq(50, 54))
    expect(isFollowingLatest('c1')).toBe(false)
    expect(getConvHasMore('c1')).toBe(true)
  })

  it('目标偏新：窗口向尾部饱和且目标必保留', () => {
    restoreConversationMessages('c1', rows(91, 100))
    mergeAroundMessages('c1', rows(85, 95), '95')
    expect(ids('c1')).toEqual(seq(95, 99))
  })

  it('目标在已加载区附近：目标保留且窗口恒 5 轮', () => {
    restoreConversationMessages('c1', rows(51, 60))
    prependOlderMessages('c1', rows(41, 50))
    mergeAroundMessages('c1', rows(35, 45), '45')
    expect(ids('c1')).toEqual(seq(45, 49))
  })
})

describe('定位锚定（anchored window）', () => {
  it('定位后进入锚定态，窗口以目标为首轮且退出跟随', () => {
    restoreConversationMessages('c1', rows(91, 100))
    mergeAroundMessages('c1', rows(45, 55), '50')
    expect(isConvAnchored('c1')).toBe(true)
    expect(ids('c1')).toEqual(seq(50, 54))
    expect(isFollowingLatest('c1')).toBe(false)
  })

  it('锚定下向上翻页：窗口向更早方向平移一轮，恒为 5 轮', () => {
    restoreConversationMessages('c1', rows(91, 100))
    mergeAroundMessages('c1', rows(45, 55), '50')
    prependOlderMessages('c1', rows(35, 44))
    expect(ids('c1')).toEqual(seq(49, 53))
    expect(userCount('c1')).toBe(TURN_KEEP_LIMIT)
    expect(isConvAnchored('c1')).toBe(true)
  })

  it('锚定下向下补页：窗口向更新方向平移一轮，目标保留且不恢复跟随', () => {
    restoreConversationMessages('c1', rows(91, 100))
    mergeAroundMessages('c1', rows(45, 55), '50')
    appendNewerMessages('c1', rows(53, 62))
    expect(ids('c1')).toEqual(seq(51, 55))
    expect(isFollowingLatest('c1')).toBe(false)
    expect(isConvAnchored('c1')).toBe(true)
  })

  it('锚定下重复定位同一页（无新行）：目标重新落到窗口首位', () => {
    restoreConversationMessages('c1', rows(91, 100))
    mergeAroundMessages('c1', rows(45, 55), '50')
    mergeAroundMessages('c1', rows(45, 55), '50')
    expect(ids('c1')).toEqual(seq(50, 54))
    expect(isConvAnchored('c1')).toBe(true)
  })

  it('未跟随时新 user 轮次到达，窗口保持不动', () => {
    restoreConversationMessages('c1', rows(91, 100))
    mergeAroundMessages('c1', rows(45, 55), '50')
    appendMessage('c1', { id: '101', role: 'user', content: 'q101', ts: 1 })
    expect(isConvAnchored('c1')).toBe(true)
    expect(ids('c1')).toEqual(seq(50, 54))
  })

  it('trimToLatestWindow 清除锚定并回到最近 5 轮跟随态', () => {
    restoreConversationMessages('c1', rows(91, 100))
    mergeAroundMessages('c1', rows(45, 55), '50')
    trimToLatestWindow('c1')
    expect(isConvAnchored('c1')).toBe(false)
    expect(ids('c1')).toEqual(seq(96, 100))
    expect(isFollowingLatest('c1')).toBe(true)
  })
})

describe('窗口辅助量', () => {
  it('windowFirstNumericId 跳过本地合成行，给出向上翻页游标', () => {
    restoreConversationMessages('c1', rows(16, 20))
    const synthetic: ChatMessage = { id: 'card-1-x', convId: 'c1', role: 'system', content: '卡片', ts: 0 }
    messagesStore.set({ byConv: { c1: [synthetic, ...(messagesStore.get().byConv['c1'] ?? [])] } })
    expect(windowFirstNumericId('c1')).toBe(16)
  })

  it('hasOlder 状态读写与清理', () => {
    restoreConversationMessages('c1', [row(1)])
    setConvHasMore('c1', false)
    expect(getConvHasMore('c1')).toBe(false)
    clearConversationMessages('c1')
    expect(getConvHasMore('c1')).toBe(true)
  })

  it('窗口边界落在合成链上时合成行随其所属轮进出，不产生 headless 乱序', () => {
    const manual: ChatMessage[] = [
      { id: 'u1', convId: 'c1', role: 'user', content: 'q1', ts: 1 },
      { id: 'a1', convId: 'c1', role: 'main', content: 'ans1', ts: 2 },
      ...Array.from({ length: 5 }, (_, i) => ({
        id: `u-synth-${i}`,
        convId: 'c1',
        role: 'user' as const,
        content: `q${i + 2}`,
        ts: 10 + i,
      })),
    ]
    messagesStore.set({ byConv: { c1: manual } })
    appendMessage('c1', { id: '7', role: 'user', content: 'q7', ts: 999 })
    const win = windowMessages('c1')
    expect(win.filter((m) => m.role === 'user').length).toBe(TURN_KEEP_LIMIT)
    expect(win[win.length - 1].id).toBe('7')
    expect(win.some((m) => m.id === 'u-synth-1')).toBe(true)
    expect(win.some((m) => m.id === 'u-synth-0')).toBe(false)
    expect(messagesStore.get().byConv['c1'].some((m) => m.id === 'u-synth-0')).toBe(true)
  })
})

describe('numericMsgId', () => {
  it('纯数字 id 返回数值；合成 id / 0 返回 null', () => {
    expect(numericMsgId('123')).toBe(123)
    expect(numericMsgId('m-173-abc')).toBeNull()
    expect(numericMsgId('card-plan-1')).toBeNull()
    expect(numericMsgId('0')).toBeNull()
    expect(numericMsgId('')).toBeNull()
  })
})
