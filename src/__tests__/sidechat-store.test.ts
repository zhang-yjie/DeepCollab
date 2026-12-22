import { beforeEach, describe, expect, it } from 'vitest'
import {
  beginSideChatTurn,
  failSideChatTurn,
  resetSideChatConv,
  resetSideChatContext,
  sideChatEventToStore,
  sideChatStore,
} from '../store/sidechat'

describe('侧边咨询 store', () => {
  beforeEach(() => {
    sideChatStore.set({ convId: '', busy: false, input: '', turns: [] })
  })

  it('发起提问后置 busy 并写入 running 轮次', () => {
    const { reqId, messages } = beginSideChatTurn('c1', '为什么这样判断')
    const s = sideChatStore.get()
    expect(s.busy).toBe(true)
    expect(s.turns.length).toBe(1)
    expect(s.turns[0].id).toBe(reqId)
    expect(s.turns[0].status).toBe('running')
    expect(s.turns[0].question).toBe('为什么这样判断')
    expect(messages).toEqual([{ role: 'user', content: '为什么这样判断' }])
  })

  it('收到 side_chat_done 后写入答案并清除 busy', () => {
    const { reqId } = beginSideChatTurn('c1', '问题')
    sideChatEventToStore({
      type: 'side_chat_done',
      conversation_id: 'c1',
      req_id: reqId,
      content: '答案',
      role: 'main',
      model: 'm1',
      anchor_msg_id: 7,
      elapsed_ms: 1200,
    })
    const s = sideChatStore.get()
    expect(s.busy).toBe(false)
    expect(s.turns[0].status).toBe('done')
    expect(s.turns[0].answer).toBe('答案')
    expect(s.turns[0].model).toBe('m1')
    expect(s.turns[0].anchorMsgId).toBe(7)
    expect(s.turns[0].elapsedMs).toBe(1200)
  })

  it('收到 side_chat_error 后置错误态并清除 busy', () => {
    const { reqId } = beginSideChatTurn('c1', '问题')
    sideChatEventToStore({ type: 'side_chat_error', conversation_id: 'c1', req_id: reqId, content: '调用失败' })
    const s = sideChatStore.get()
    expect(s.busy).toBe(false)
    expect(s.turns[0].status).toBe('error')
    expect(s.turns[0].error).toBe('调用失败')
    expect(s.turns[0].answer).toBe('')
  })

  it('side_chat_delta 按 kind 累积思考与正文，done 以完整正文收口', () => {
    const { reqId } = beginSideChatTurn('c1', '问题')
    sideChatEventToStore({ type: 'side_chat_delta', req_id: reqId, kind: 'reasoning', delta: '想一' })
    sideChatEventToStore({ type: 'side_chat_delta', req_id: reqId, kind: 'reasoning', delta: '想二' })
    sideChatEventToStore({ type: 'side_chat_delta', req_id: reqId, kind: 'content', delta: '答一' })
    let s = sideChatStore.get()
    expect(s.turns[0].reasoning).toBe('想一想二')
    expect(s.turns[0].answer).toBe('答一')
    expect(s.turns[0].status).toBe('running')
    expect(s.busy).toBe(true)

    sideChatEventToStore({ type: 'side_chat_done', req_id: reqId, content: '答一答二', model: 'm1' })
    s = sideChatStore.get()
    expect(s.turns[0].status).toBe('done')
    expect(s.turns[0].answer).toBe('答一答二')
    expect(s.turns[0].reasoning).toBe('想一想二')
    expect(s.busy).toBe(false)
  })

  it('增量事件 req_id 不匹配或 delta 为空时不改状态', () => {
    const { reqId } = beginSideChatTurn('c1', '问题')
    sideChatEventToStore({ type: 'side_chat_delta', req_id: 'other', kind: 'content', delta: 'x' })
    sideChatEventToStore({ type: 'side_chat_delta', req_id: reqId, kind: 'content', delta: '' })
    const s = sideChatStore.get()
    expect(s.turns[0].answer).toBe('')
    expect(s.turns[0].reasoning).toBe('')
    expect(s.busy).toBe(true)
  })

  it('req_id 不匹配的事件被忽略，不误伤其它轮次', () => {
    const { reqId } = beginSideChatTurn('c1', '问题')
    sideChatEventToStore({ type: 'side_chat_done', conversation_id: 'c1', req_id: 'other', content: '别的答案' })
    const s = sideChatStore.get()
    expect(s.turns[0].status).toBe('running')
    expect(s.turns[0].answer).toBe('')
    expect(s.busy).toBe(true)
    expect(s.turns[0].id).toBe(reqId)
  })

  it('多轮历史按 user/assistant 交替下发，失败轮次不进历史', () => {
    const first = beginSideChatTurn('c1', 'q1')
    sideChatEventToStore({ type: 'side_chat_done', req_id: first.reqId, content: 'a1' })
    const second = beginSideChatTurn('c1', 'q2')
    expect(second.messages).toEqual([
      { role: 'user', content: 'q1' },
      { role: 'assistant', content: 'a1' },
      { role: 'user', content: 'q2' },
    ])
    sideChatEventToStore({ type: 'side_chat_error', req_id: second.reqId, content: '失败' })
    const third = beginSideChatTurn('c1', 'q3')
    expect(third.messages).toEqual([
      { role: 'user', content: 'q1' },
      { role: 'assistant', content: 'a1' },
      { role: 'user', content: 'q3' },
    ])
  })

  it('连接未就绪时该轮置为错误且 busy 复位', () => {
    const { reqId } = beginSideChatTurn('c1', '问题')
    failSideChatTurn(reqId, '连接未就绪，请稍后重试')
    const s = sideChatStore.get()
    expect(s.busy).toBe(false)
    expect(s.turns[0].status).toBe('error')
    expect(s.turns[0].error).toBe('连接未就绪，请稍后重试')
  })

  it('切换会话清空问答历史与 busy', () => {
    const { reqId } = beginSideChatTurn('c1', '问题')
    sideChatEventToStore({ type: 'side_chat_done', req_id: reqId, content: '答案' })
    resetSideChatConv('c2')
    const s = sideChatStore.get()
    expect(s.convId).toBe('c2')
    expect(s.turns.length).toBe(0)
    expect(s.busy).toBe(false)
    expect(s.input).toBe('')
  })

  it('重置上下文丢弃本窗口问答，下一轮只带新问题；运行中不允许重置', () => {
    const first = beginSideChatTurn('c1', 'q1')
    sideChatEventToStore({ type: 'side_chat_done', req_id: first.reqId, content: 'a1' })
    resetSideChatContext()
    expect(sideChatStore.get().turns).toHaveLength(0)
    expect(sideChatStore.get().busy).toBe(false)
    expect(beginSideChatTurn('c1', 'q2').messages).toEqual([{ role: 'user', content: 'q2' }])

    resetSideChatContext()
    expect(sideChatStore.get().turns).toHaveLength(1)
    expect(sideChatStore.get().busy).toBe(true)
  })
})
