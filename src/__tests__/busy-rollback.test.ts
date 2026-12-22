import { beforeEach, describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import {
  clearConversationMessages,
  messagesStore,
  rollbackBusyChat,
  type ChatMessage,
} from '../store/messages'

const CONV = 'conv-busy'

const mk = (over: Partial<ChatMessage> & { id: string }): ChatMessage => ({
  convId: CONV,
  role: 'main',
  content: '',
  ts: Date.now(),
  ...over,
})

const list = () => messagesStore.get().byConv[CONV] ?? []

beforeEach(() => {
  messagesStore.set({ byConv: {} })
  clearConversationMessages(CONV)
})

describe('rollbackBusyChat 忙锁拒绝回滚', () => {
  it('移除尾部乐观用户气泡及其后的空流式占位，保留历史消息与有内容的流式消息', () => {
    messagesStore.set({
      byConv: {
        [CONV]: [
          mk({ id: '1', role: 'user', content: '历史问题' }),
          mk({ id: 'm-1', streaming: true, flow: [{ kind: 'thinking', segId: 's1', text: '思考内容', ts: 1 }] }),
          mk({ id: 'u-100', role: 'user', content: '被拒的消息', ts: Date.now(), optimistic: true }),
          mk({ id: 'm-101', streaming: true }),
        ],
      },
    })
    const removed = rollbackBusyChat(CONV)
    expect(removed).toEqual(['被拒的消息'])
    expect(list().map((m) => m.id)).toEqual(['1', 'm-1'])
    expect(list()[1].streaming).toBe(true)
  })

  it('乐观用户消息超过时限时不回滚', () => {
    messagesStore.set({
      byConv: {
        [CONV]: [
          mk({ id: 'u-100', role: 'user', content: '旧消息', ts: Date.now() - 11 * 60 * 1000, optimistic: true }),
        ],
      },
    })
    expect(rollbackBusyChat(CONV)).toEqual([])
    expect(list()).toHaveLength(1)
  })

  it('占位有内容时占位保留，仅移除乐观用户气泡', () => {
    messagesStore.set({
      byConv: {
        [CONV]: [
          mk({ id: 'u-100', role: 'user', content: '被拒的消息', ts: Date.now(), optimistic: true }),
          mk({ id: 'm-101', streaming: true, flow: [{ kind: 'thinking', segId: 's2', text: '旧一轮思考', ts: 2 }] }),
        ],
      },
    })
    const removed = rollbackBusyChat(CONV)
    expect(removed).toEqual(['被拒的消息'])
    expect(list().map((m) => m.id)).toEqual(['m-101'])
    expect(list()[0].streaming).toBe(true)
  })

  it('无乐观用户气泡时不改动任何消息', () => {
    messagesStore.set({
      byConv: {
        [CONV]: [
          mk({ id: '1', role: 'user', content: '历史问题' }),
          mk({ id: 'm-101', streaming: true }),
        ],
      },
    })
    expect(rollbackBusyChat(CONV)).toEqual([])
    expect(list()).toHaveLength(2)
  })
})

describe('busy 拒绝回滚接线（App.tsx 源级断言）', () => {
  const appSrc = readFileSync(join(process.cwd(), 'src', 'App.tsx'), 'utf-8')

  it('忙锁拒绝 error 走 rollbackBusyChat，不再 finalize 流式占位', () => {
    const m = appSrc.match(/case 'error':[\s\S]{0,800}?break/)
    expect(m).toBeTruthy()
    const block = m![0]
    expect(block).toContain("includes('会话有进行中任务')")
    expect(block).toContain('rollbackBusyChat(')
    expect(block).toContain('finalizeStreamingForConfirm(')
  })

  it('sendChatContent 用户气泡带 optimistic 标记', () => {
    expect(appSrc).toMatch(/id: clientMsgId,[\s\S]{0,200}?optimistic: true/)
    expect(appSrc).toMatch(/clientId: clientMsgId/)
    expect(appSrc).toMatch(/const clientMsgId = newLocalMsgId\('u'\)/)
  })
})
