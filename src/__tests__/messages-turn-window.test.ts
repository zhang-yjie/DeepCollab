import { beforeEach, describe, expect, it } from 'vitest'
import type { ChatMessage } from '../store/messages'
import { appendMessage, getConvHasMore, messagesStore, setConvHasMore, startStreamingMessage, windowMessages } from '../store/messages'

// 真实 id 形态：user 行为数字 id（100+i），assistant 行为数字 id（200+i）
function seedTurns(convId: string, turns: number, extra?: (i: number) => ChatMessage[]) {
  const rows: ChatMessage[] = []
  for (let i = 1; i <= turns; i++) {
    rows.push({ id: String(100 + i), convId, role: 'user', content: `q${i}`, ts: i * 10 })
    rows.push({ id: String(200 + i), convId, role: 'main', content: `ans${i}`, ts: i * 10 + 1 })
    if (extra) rows.push(...extra(i))
  }
  messagesStore.set({ byConv: { [convId]: rows } })
}

beforeEach(() => {
  messagesStore.set({ byConv: {} })
})

describe('直播消息轮窗口（保留最近 5 轮）', () => {
  it('超过 5 轮时最早轮次整轮卸载，仅保留最近 5 轮', () => {
    seedTurns('tw-a', 11)
    setConvHasMore('tw-a', false)
    appendMessage('tw-a', { id: '112', role: 'user', content: 'q12', ts: 999 })
    const list = windowMessages('tw-a')
    expect(list.some((m) => m.id === '101' || m.id === '201' || m.id === '107' || m.id === '207')).toBe(false)
    expect(list[0].id).toBe('108')
    expect(list.filter((m) => m.role === 'user')).toHaveLength(5)
    expect(getConvHasMore('tw-a')).toBe(false)
    expect(messagesStore.get().byConv['tw-a'].some((m) => m.id === '101')).toBe(true)
  })

  it('流式输出中的最新占位不被裁剪', () => {
    seedTurns('tw-b', 11)
    appendMessage('tw-b', { id: '112', role: 'user', content: 'q12', ts: 999 })
    startStreamingMessage('tw-b')
    const list = windowMessages('tw-b')
    expect(list[list.length - 1].streaming).toBe(true)
    expect(list.filter((m) => m.role === 'user')).toHaveLength(5)
  })

  it('第 6 轮到达即收敛到 5 轮，首轮整轮卸载', () => {
    seedTurns('tw-e', 5)
    appendMessage('tw-e', { id: '106', role: 'user', content: 'q6', ts: 999 })
    const list = windowMessages('tw-e')
    expect(list[0].id).toBe('102')
    expect(list.some((m) => m.id === '101' || m.id === '201')).toBe(false)
    expect(list.filter((m) => m.role === 'user')).toHaveLength(5)
  })

  it('不足 5 轮不裁剪也不误标可向上分页', () => {
    seedTurns('tw-c', 4)
    setConvHasMore('tw-c', false)
    appendMessage('tw-c', { id: '105', role: 'user', content: 'q5', ts: 999 })
    const list = windowMessages('tw-c')
    expect(list.some((m) => m.id === '101')).toBe(true)
    expect(getConvHasMore('tw-c')).toBe(false)
  })

  it('轮内系统提示随所属轮次整轮卸载', () => {
    seedTurns('tw-d', 11, (i) =>
      i === 1
        ? [
            { id: 's1a', convId: 'tw-d', role: 'system', content: 'busy', ts: 12 },
            { id: 's1b', convId: 'tw-d', role: 'system', content: 'plan', ts: 13 },
          ]
        : [],
    )
    appendMessage('tw-d', { id: '112', role: 'user', content: 'q12', ts: 999 })
    const list = windowMessages('tw-d')
    expect(list.some((m) => m.id === 's1a' || m.id === 's1b')).toBe(false)
    expect(list[0].id).toBe('108')
  })
})
