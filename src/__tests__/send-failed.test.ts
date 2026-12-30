import { beforeEach, describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import {
  clearConversationMessages,
  clearSendFailed,
  doneEventToStore,
  finalizeFailedTurn,
  markSendFailed,
  markStoppedTurn,
  messagesStore,
  removeFailedMessage,
  restoreConversationMessages,
  startStreamingMessage,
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
  it('clearSendFailed 只清最后一条用户消息的失败标记，历史失败保留', () => {
    seed([
      mk({ id: 'u-1', content: '旧失败', sendFailed: true }),
      mk({ id: 'm-1', role: 'main', content: 'x', streaming: false }),
      mk({ id: 'u-2', content: 'a', sendFailed: true }),
    ])
    clearSendFailed(CONV)
    expect(list()[2].sendFailed).toBe(false)
    expect(list()[0].sendFailed).toBe(true)
  })

  it('新一波流开始不清历史失败消息的标记', () => {
    seed([
      mk({ id: 'u-1', content: '第一条失败', sendFailed: true }),
      mk({ id: 'm-1', role: 'expert', content: '连接超时，请检查网络或 API 地址', interrupted: true }),
      mk({ id: 'u-2', content: '新消息', optimistic: true }),
    ])
    startStreamingMessage(CONV)
    expect(list()[0].sendFailed).toBe(true)
  })

  it('两条失败消息：撤回后一条，前一条重新标失败（无需切对话）', () => {
    seed([
      mk({ id: 'u-1', content: '第一条失败' }),
      mk({ id: 'm-1', role: 'expert', content: '连接超时，请检查网络或 API 地址', interrupted: true }),
      mk({ id: 'u-2', content: '第二条失败', sendFailed: true }),
      mk({ id: 'm-2', role: 'expert', content: '连接超时，请检查网络或 API 地址', interrupted: true }),
    ])
    removeFailedMessage(CONV, 'u-2')
    expect(list().map((m) => m.id)).toEqual(['u-1', 'm-1'])
    expect(list()[0].sendFailed).toBe(true)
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

describe('inferSendFailed 加载推断', () => {
  const row = (id: number, role: string, content: string, msgType = 'normal') => ({
    id: String(id),
    role,
    content,
    msg_type: msgType,
    speaker: role === 'user' ? 'user' : 'expert',
    client_msg_id: `${role}-${id}`,
    ts: 1700000000000 + id,
  })

  it('最后一条用户消息后紧跟 interrupted 提示 → 标 sendFailed', () => {
    restoreConversationMessages(
      CONV,
      [
        row(1, 'user', '问题'),
        row(2, 'assistant', '连接超时，请检查网络或 API 地址', 'interrupted'),
      ],
      { abortReason: 'llm_error' },
    )
    expect(list().map((m) => m.id)).toEqual(['1', '2'])
    expect(list()[0].sendFailed).toBe(true)
    expect(list()[1].interrupted).toBe(true)
  })

  it("abortReason='user'（用户手动停止）也推断失败标记", () => {
    restoreConversationMessages(
      CONV,
      [row(1, 'user', '问题'), row(2, 'assistant', '部分产出', 'interrupted')],
      { abortReason: 'user' },
    )
    expect(list()[0].sendFailed).toBe(true)
  })

  it("abortReason='user' 且停止时无任何助手消息 → 仍推断失败标记", () => {
    restoreConversationMessages(CONV, [row(1, 'user', '问题')], { abortReason: 'user' })
    expect(list()[0].sendFailed).toBe(true)
  })

  it("abortReason='user' 但该轮已有正常助手产出 → 不推断失败标记", () => {
    restoreConversationMessages(
      CONV,
      [row(1, 'user', '问题'), row(2, 'assistant', '完整回复')],
      { abortReason: 'user' },
    )
    expect(list()[0].sendFailed).toBeUndefined()
  })

  it('该轮有正常 assistant 产出时不推断失败标记', () => {
    restoreConversationMessages(CONV, [row(1, 'user', '问题'), row(2, 'assistant', '正常回答')])
    expect(list()[0].sendFailed).toBeUndefined()
  })
})

describe('removeFailedMessage 删除 interrupted 提示', () => {
  it('删除失败用户消息时一并删掉其后的 interrupted 提示', () => {
    seed([
      mk({ id: 'u-old', content: '旧消息' }),
      mk({ id: 'm-old', role: 'main', content: '旧回复', streaming: false }),
      mk({ id: 'u-1', content: '失败消息', sendFailed: true }),
      mk({ id: 'm-int', role: 'expert', content: '连接超时，请检查网络或 API 地址', interrupted: true }),
    ])
    removeFailedMessage(CONV, 'u-1')
    expect(list().map((m) => m.id)).toEqual(['u-old', 'm-old'])
  })
})

describe('markStoppedTurn 用户手动停止（pipeline_abort user）', () => {
  it('标最后一条用户消息 sendFailed，其后的流式助手消息标 interrupted', () => {
    seed([
      mk({ id: 'u-old', content: '旧消息' }),
      mk({ id: 'm-old', role: 'main', content: '旧回复', streaming: false }),
      mk({ id: 'u-1', content: '被停止的消息' }),
      mk({ id: 'm-1', role: 'main', content: '部分产出', streaming: true }),
    ])
    markStoppedTurn(CONV)
    const l = list()
    expect(l.map((m) => m.id)).toEqual(['u-old', 'm-old', 'u-1', 'm-1'])
    expect(l[2].sendFailed).toBe(true)
    expect(l[3].interrupted).toBe(true)
    expect(l[0].sendFailed).toBeUndefined()
    expect(l[1].interrupted).toBeUndefined()
  })

  it('停止时尚未产出（无流式占位）→ 仍标最后一条用户消息', () => {
    seed([mk({ id: 'u-1', content: '刚发出就被停止' })])
    markStoppedTurn(CONV)
    expect(list()[0].sendFailed).toBe(true)
  })

  it('末尾已追加新用户消息（待发条目立即发送）→ 只标被停止的那一条，不误标新消息', () => {
    seed([
      mk({ id: 'u-old', content: '进行中的那条' }),
      mk({ id: 'm-1', role: 'main', content: '部分产出', streaming: true }),
      mk({ id: 'u-new', content: '待发立即发送的新消息', optimistic: true }),
    ])
    markStoppedTurn(CONV)
    const l = list()
    expect(l[0].sendFailed).toBe(true)
    expect(l[1].interrupted).toBe(true)
    expect(l[2].sendFailed).toBeUndefined()
    expect(l[2].interrupted).toBeUndefined()
  })

  it('停止后撤回：removeFailedMessage 连带删除 interrupted 部分产出', () => {
    seed([
      mk({ id: 'u-1', content: '被停止的消息' }),
      mk({ id: 'm-1', role: 'main', content: '部分产出', streaming: true }),
    ])
    markStoppedTurn(CONV)
    removeFailedMessage(CONV, 'u-1')
    expect(list()).toHaveLength(0)
  })

  it('该轮已有正常完成的助手产出（非流式、非 interrupted）→ 不误标', () => {
    seed([
      mk({ id: 'u-1', content: '问题' }),
      mk({ id: 'm-1', role: 'main', content: '完整回复', streaming: false }),
    ])
    markStoppedTurn(CONV)
    expect(list()[0].sendFailed).toBeUndefined()
    expect(list()[1].interrupted).toBeUndefined()
  })
})

describe('pipeline_abort 停止接线（App.tsx 源级断言）', () => {
  const appSrc = readFileSync(join(process.cwd(), 'src', 'App.tsx'), 'utf-8')

  it('abort_reason=user 时调 markStoppedTurn，且先于 finalizeStreamingForConfirm', () => {
    const m = appSrc.match(/case 'pipeline_abort':[\s\S]{0,600}?break/)
    expect(m).toBeTruthy()
    const block = m![0]
    expect(block).toContain("ev.abort_reason === 'user'")
    expect(block).toContain('markStoppedTurn(')
    expect(block.indexOf('markStoppedTurn(')).toBeLessThan(block.indexOf('finalizeStreamingForConfirm('))
  })
})

describe('done 流中断（interrupted）→ 撤回/重发', () => {
  it('done 带 interrupted：助手消息标 interrupted，用户消息标 sendFailed', () => {
    seed([mk({ id: 'u-1', content: '问题', optimistic: true })])
    startStreamingMessage(CONV)
    doneEventToStore({
      type: 'done',
      conversation_id: CONV,
      content: '半截回复\n\n流输出中断，请稍后重试',
      interrupted: true,
    })
    const l = list()
    expect(l[0].sendFailed).toBe(true)
    expect(l[1].interrupted).toBe(true)
    expect(l[1].streaming).toBe(false)
  })

  it('done 不带 interrupted：正常收尾不标失败', () => {
    seed([mk({ id: 'u-1', content: '问题', optimistic: true })])
    startStreamingMessage(CONV)
    doneEventToStore({ type: 'done', conversation_id: CONV, content: '正常回复' })
    const l = list()
    expect(l[0].sendFailed).toBeUndefined()
    expect(l[1].interrupted).toBeUndefined()
  })

  it('流中断后撤回：removeFailedMessage 连同 interrupted 助手消息一起删', () => {
    seed([mk({ id: 'u-1', content: '问题', optimistic: true })])
    startStreamingMessage(CONV)
    doneEventToStore({
      type: 'done',
      conversation_id: CONV,
      content: '半截回复\n\n流输出中断，请稍后重试',
      interrupted: true,
    })
    removeFailedMessage(CONV, list()[0].id)
    expect(list()).toHaveLength(0)
  })
})
