import { beforeEach, describe, expect, it } from 'vitest'
import {
  messagesStore,
  restoreConversationMessages,
  restoreLatestWindow,
  type ChatMessage,
} from './messages'

const now = Date.now()

type Spec = Array<[number, 'user' | 'assistant', string]>

function rows(spec: Spec): Array<Record<string, unknown>> {
  return spec.map(([id, role, content]) => ({
    id: String(id),
    role,
    content,
    speaker: role === 'assistant' ? 'worker' : 'user',
    msg_type: 'normal',
  }))
}

function history(): ChatMessage[] {
  const list: ChatMessage[] = []
  for (let t = 0; t < 5; t++) {
    list.push({ id: String(t * 2 + 1), convId: 'c1', role: 'user', content: `u${t + 1}`, ts: now })
    list.push({ id: String(t * 2 + 2), convId: 'c1', role: 'main', content: `a${t + 1}`, ts: now })
  }
  return list
}

function withPending(optimistic: string): ChatMessage[] {
  return [
    ...history(),
    { id: 'u-pending', convId: 'c1', role: 'user', content: optimistic, optimistic: true, ts: now },
    { id: 'm-live', convId: 'c1', role: 'main', content: '', thinking: '思考中', streaming: true, ts: now },
  ]
}

const LONG_A = '我切换回会话后，模型回复是有了，但是用户发的消息丢失了，这里需要把用户消息也单独存一下吧？'
const LONG_B = `${LONG_A}而且我会话切回来，思考中的位置不对，这个地方也得改改`

describe('切回会话：用户消息与流式占位', () => {
  beforeEach(() => {
    messagesStore.set({ byConv: {} })
  })

  it('后端页含该用户消息：消息唯一且流式占位排在它后面', () => {
    messagesStore.set({ byConv: { c1: withPending('USER_NEW') } })
    restoreConversationMessages(
      'c1',
      rows([
        [3, 'user', 'u2'], [4, 'assistant', 'a2'],
        [5, 'user', 'u3'], [6, 'assistant', 'a3'],
        [7, 'user', 'u4'], [8, 'assistant', 'a4'],
        [9, 'user', 'u5'], [10, 'assistant', 'a5'],
        [11, 'user', 'USER_NEW'], [12, 'assistant', 'PARTIAL'],
      ]),
    )
    const list = messagesStore.get().byConv['c1'] ?? []
    const users = list.filter((m) => m.content === 'USER_NEW')
    expect(users.length).toBe(1)
    expect(users[0].id).toBe('11')
    const live = list.filter((m) => m.streaming)
    expect(live.length).toBe(1)
    expect(list.indexOf(live[0])).toBeGreaterThan(list.indexOf(users[0]))
  })

  it('后端页不含该用户消息：乐观消息保留在窗口内', () => {
    messagesStore.set({ byConv: { c1: withPending('USER_NEW') } })
    restoreConversationMessages(
      'c1',
      rows([
        [5, 'user', 'u3'], [6, 'assistant', 'a3'],
        [7, 'user', 'u4'], [8, 'assistant', 'a4'],
        [9, 'user', 'u5'], [10, 'assistant', 'a5'],
        [12, 'assistant', 'PARTIAL'], [13, 'assistant', 'TOOL1'],
        [14, 'assistant', 'TOOL2'], [15, 'assistant', 'TOOL3'],
      ]),
    )
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.filter((m) => m.content === 'USER_NEW').length).toBe(1)
  })

  it('乐观消息是另一条用户消息的前缀时不被误判为已落库', () => {
    const state = withPending(LONG_A)
    messagesStore.set({ byConv: { c1: state } })
    restoreConversationMessages(
      'c1',
      rows([
        [5, 'user', 'u3'], [6, 'assistant', 'a3'],
        [7, 'user', 'u4'], [8, 'assistant', 'a4'],
        [9, 'user', 'u5'], [10, 'assistant', 'a5'],
        [11, 'user', LONG_B], [12, 'assistant', 'PARTIAL'],
      ]),
    )
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list.filter((m) => m.content === LONG_A).length).toBe(1)
  })

  it('restoreLatestWindow 下同样保持用户消息与流式占位的顺序', () => {
    messagesStore.set({ byConv: { c1: withPending('USER_NEW') } })
    restoreLatestWindow(
      'c1',
      rows([
        [5, 'user', 'u3'], [6, 'assistant', 'a3'],
        [7, 'user', 'u4'], [8, 'assistant', 'a4'],
        [9, 'user', 'u5'], [10, 'assistant', 'a5'],
        [11, 'user', 'USER_NEW'], [12, 'assistant', 'PARTIAL'],
      ]),
    )
    const list = messagesStore.get().byConv['c1'] ?? []
    const users = list.filter((m) => m.content === 'USER_NEW')
    expect(users.length).toBe(1)
    const live = list.filter((m) => m.streaming)
    expect(live.length).toBe(1)
    expect(list.indexOf(live[0])).toBeGreaterThan(list.indexOf(users[0]))
  })

  it('恢复页不含乐观行的落库行：它保持原位而不被搬到最新位置', () => {
    const stale: ChatMessage = {
      id: 'u-1700000000000-old',
      convId: 'c1',
      role: 'user',
      content: 'OLD_ASK',
      optimistic: true,
      ts: now,
    }
    messagesStore.set({ byConv: { c1: [stale, ...history()] } })
    restoreConversationMessages(
      'c1',
      rows([
        [9, 'user', 'u5'], [10, 'assistant', 'a5'],
        [11, 'user', 'u6'], [12, 'assistant', 'a6'],
      ]),
    )
    const list = messagesStore.get().byConv['c1'] ?? []
    expect(list[0].id).toBe('u-1700000000000-old')
    expect(list.filter((m) => m.content === 'OLD_ASK').length).toBe(1)
    expect(list[list.length - 1].id).toBe('12')
  })
})
