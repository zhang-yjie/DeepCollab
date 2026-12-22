import { beforeEach, describe, expect, it } from 'vitest'
import {
  appendMessage,
  doneEventToStore,
  messagesStore,
  restoreConversationMessages,
  startStreamingMessage,
} from './messages'

const MIN = 60 * 1000

function rows(spec: Array<[number, string, string]>) {
  return spec.map(([id, role, content]) => ({
    id: String(id),
    role,
    content,
    msg_type: 'normal',
    speaker: role === 'assistant' ? 'main' : 'user',
  }))
}

describe('repro: 首条乐观用户行位置', () => {
  beforeEach(() => messagesStore.set({ byConv: {} }))

  it('落库行滑出分页窗口后，恢复时乐观行被推到末尾', () => {
    const t0 = Date.now() - 90 * MIN
    const cid = 'u-1792023751652-v4158c'
    appendMessage('c1', { id: cid, clientId: cid, role: 'user', content: 'Q1', ts: t0, optimistic: true })
    startStreamingMessage('c1')
    doneEventToStore({ type: 'done', conversation_id: 'c1', speaker: 'main', content: 'A1', msg_id: 6909 })

    const later: Array<[number, string, string]> = [
      [6910, 'user', 'Q2'], [6911, 'assistant', 'A2'],
      [6912, 'user', 'Q3'], [6913, 'assistant', 'A3'],
      [6914, 'user', 'Q4'], [6915, 'assistant', 'A4'],
      [6916, 'user', 'Q5'], [6917, 'assistant', 'A5'],
      [6918, 'user', 'Q6'], [6919, 'assistant', 'A6'],
      [6920, 'user', 'Q7'], [6921, 'assistant', 'A7'],
      [6922, 'user', 'Q8'], [6923, 'assistant', 'A8'],
    ]
    restoreConversationMessages('c1', rows(later.slice(-10)))

    const list = messagesStore.get().byConv['c1'] ?? []
    console.log('ORDER:', list.map((m) => `${m.id}:${m.content}`).join(' | '))
    expect(list.length).toBeGreaterThan(0)
  })
})
