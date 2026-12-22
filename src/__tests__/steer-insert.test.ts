import { describe, expect, it } from 'vitest'
import { insertSteerMessage, messagesStore } from '../store/messages'
import type { ChatMessage } from '../store/messages'

function msg(id: string, role: ChatMessage['role'], content: string, extra?: Partial<ChatMessage>): ChatMessage {
  return { id, convId: 'c1', role, content, ts: 1, ...extra }
}

describe('insertSteerMessage（强制中途引导插入位置）', () => {
  it('模型正在输出（末尾 streaming）时，插到最后一条非流式 assistant 之后', () => {
    messagesStore.set({
      byConv: {
        c1: [
          msg('u1', 'user', 'u'),
          msg('m1', 'main', 'a1'),
          msg('m2', 'main', 'a2', { streaming: true }),
        ],
      },
    })
    insertSteerMessage('c1', { id: 's1', role: 'user', content: '引导', ts: 2 })
    expect(messagesStore.get().byConv.c1.map((m) => m.id)).toEqual(['u1', 'm1', 's1', 'm2'])
  })

  it('末尾无 streaming 时紧跟最后一条 assistant', () => {
    messagesStore.set({
      byConv: {
        c1: [msg('u1', 'user', 'u'), msg('m1', 'main', 'a1')],
      },
    })
    insertSteerMessage('c1', { id: 's1', role: 'user', content: '引导', ts: 2 })
    expect(messagesStore.get().byConv.c1.map((m) => m.id)).toEqual(['u1', 'm1', 's1'])
  })

  it('非 assistant 结尾（工具卡片等）时仍插到最后一条 assistant 之后', () => {
    messagesStore.set({
      byConv: {
        c1: [
          msg('u1', 'user', 'u'),
          msg('m1', 'main', 'a1'),
          msg('sys1', 'system', 'tool card'),
        ],
      },
    })
    insertSteerMessage('c1', { id: 's1', role: 'user', content: '引导', ts: 2 })
    expect(messagesStore.get().byConv.c1.map((m) => m.id)).toEqual(['u1', 'm1', 's1', 'sys1'])
  })
})
