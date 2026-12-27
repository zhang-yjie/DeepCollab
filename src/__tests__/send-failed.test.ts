import { beforeEach, describe, expect, it } from 'vitest'
import {
  clearConversationMessages,
  clearSendFailed,
  finalizeFailedTurn,
  markSendFailed,
  messagesStore,
  removeFailedMessage,
  type ChatMessage,
} from '../store/messages'

const CONV = 'conv-send-fail'

const mk = (over: Partial<ChatMessage> & { id: string }): ChatMessage => ({
  convId: CONV,
  role: 'user',
  content: '',
  ts: Date.now(),
  ...over,
})

const list = () => messagesStore.get().byConv[CONV] ?? []

const seed = (msgs: ChatMessage[]) => messagesStore.set({ byConv: { [CONV]: msgs } })

beforeEach(() => {
  messagesStore.set({ byConv: {} })
  clearConversationMessages(CONV)
})

describe('markSendFailed 发送失败标记', () => {
  it('按 clientMsgId 标记失败用户消息，并移除其后的空流式占位', () => {
    seed([
      mk({ id: 'u-1', content: '没发出去的消息', optimistic: true }),
      mk({ id: 'm-1', role: 'main', streaming: true }),
    ])
    markSendFailed(CONV, 'u-1')
    expect(list().map((m) => m.id)).toEqual(['u-1'])
    expect(list()[0].sendFailed).toBe(true)
  })

  it('缺省 clientMsgId 时标记最后一条用户消息', () => {
    seed([
      mk({ id: 'u-old', content: '旧消息', ts: Date.now() - 60000 }),
      mk({ id: 'u-new', content: '新消息', optimistic: true }),
    ])
    markSendFailed(CONV)
    expect(list().find((m) => m.id === 'u-new')?.sendFailed).toBe(true)
    expect(list().find((m) => m.id === 'u-old')?.sendFailed).toBeUndefined()
  })

  it('该轮已有助手产出时不标记失败', () => {
    seed([
      mk({ id: 'u-1', content: '问题', optimistic: true }),
      mk({ id: 'm-1', role: 'main', content: '有内容的回复', streaming: false }),
    ])
    markSendFailed(CONV, 'u-1')
    expect(list().find((m) => m.id === 'u-1')?.sendFailed).toBeUndefined()
  })

})

describe('clearSendFailed / removeFailedMessage', () => {
  it('clearSendFailed 清除全部失败标记', () => {
    seed([
      mk({ id: 'u-1', content: 'a', sendFailed: true }),
      mk({ id: 'm-1', role: 'main', content: 'x', streaming: false }),
    ])
    clearSendFailed(CONV)
    expect(list()[0].sendFailed).toBe(false)
  })

  it('removeFailedMessage 删除该用户消息与其后的空流式占位，保留之前消息', () => {
    seed([
      mk({ id: 'u-old', content: '旧消息' }),
      mk({ id: 'm-old', role: 'main', content: '旧回复', streaming: false }),
      mk({ id: 'u-1', content: '失败消息', sendFailed: true }),
      mk({ id: 'm-1', role: 'main', streaming: true }),
    ])
    removeFailedMessage(CONV, 'u-1')
    expect(list().map((m) => m.id)).toEqual(['u-old', 'm-old'])
  })
})

describe('finalizeFailedTurn 失败收尾', () => {
  it('清掉空流式占位并给最后一条用户消息标失败', () => {
    seed([
      mk({ id: 'u-old', content: '旧消息' }),
      mk({ id: 'u-1', content: '失败消息', optimistic: true }),
      mk({ id: 'm-1', role: 'main', streaming: true }),
    ])
    finalizeFailedTurn(CONV)
    expect(list().map((m) => m.id)).toEqual(['u-old', 'u-1'])
    expect(list()[1].sendFailed).toBe(true)
  })
})
