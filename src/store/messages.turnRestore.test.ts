import { beforeEach, describe, expect, it } from 'vitest'
import {
  appendMessage,
  doneEventToStore,
  messagesStore,
  prependOlderMessages,
  restoreConversationMessages,
  startStreamingMessage,
  streamingEventToStore,
  type ChatMessage,
} from './messages'

const STALE = Date.now() - 60_000

function turns(startId: number, count: number, ts: number): ChatMessage[] {
  const out: ChatMessage[] = []
  let id = startId
  for (let i = 0; i < count; i++) {
    out.push({ id: String(id), convId: 'c1', role: 'user', content: `u${id}`, ts })
    id++
    out.push({ id: String(id), convId: 'c1', role: 'main', content: `a${id}`, ts })
    id++
  }
  return out
}

function extraTurn(id: number, user: string, assistant: string): ChatMessage[] {
  return [
    { id: String(id), convId: 'c1', role: 'user', content: user, ts: STALE },
    { id: String(id + 1), convId: 'c1', role: 'main', content: assistant, ts: STALE },
  ]
}

function backend(list: ChatMessage[]): Array<Record<string, unknown>> {
  return list.map((m) => ({
    id: m.id,
    role: m.role === 'user' ? 'user' : 'assistant',
    speaker: m.role === 'user' ? 'user' : 'main',
    msg_type: 'normal',
    content: m.content,
  }))
}

function list(): ChatMessage[] {
  return messagesStore.get().byConv['c1'] ?? []
}

function startPendingTurn(convId: string, user: string, delta: string, ts = STALE): void {
  appendMessage(convId, { id: `u-${ts}`, role: 'user', content: user, ts, optimistic: true })
  startStreamingMessage(convId, { seg_id: 's1', role: 'main' })
  streamingEventToStore({ type: 'token', delta, conversation_id: convId })
}

describe('切回会话：按轮归属回填暂存的本轮行', () => {
  beforeEach(() => {
    messagesStore.set({ byConv: {} })
  })

  it('上翻平移窗口后本轮用户行与流式行仍在内存，恢复后端数据后用户行在前，思考段与正文完整', () => {
    messagesStore.set({ byConv: { c1: turns(100, 7, STALE) } })
    startPendingTurn('c1', '新问题', '正在输出的正文')
    prependOlderMessages('c1', backend(turns(1, 6, STALE)), 'shift')
    expect(list().some((m) => m.content === '新问题')).toBe(true)
    expect(list().some((m) => m.streaming)).toBe(true)

    restoreConversationMessages('c1', backend(turns(100, 7, STALE)), { adoptDraft: false })

    const user = list().find((m) => m.content === '新问题')
    const live = list().find((m) => m.streaming)
    expect(user).toBeTruthy()
    expect(live?.content).toBe('正在输出的正文')
    expect(live?.flow?.[0]?.segId).toBe('s1')
    expect(list().indexOf(user!)).toBeLessThan(list().indexOf(live!))
  })

  it('后端已落库该用户消息时，乐观行被数字行取代且流式行排在该轮内', () => {
    messagesStore.set({ byConv: { c1: turns(100, 7, STALE) } })
    startPendingTurn('c1', '新问题', 'PARTIAL2')
    prependOlderMessages('c1', backend(turns(1, 6, STALE)), 'shift')

    restoreConversationMessages(
      'c1',
      backend([...turns(100, 7, STALE), ...extraTurn(114, '新问题', 'PARTIAL')]),
      { adoptDraft: false },
    )

    const users = list().filter((m) => m.content === '新问题')
    expect(users.length).toBe(1)
    expect(users[0].id).toBe('114')
    const live = list().find((m) => m.streaming)
    expect(live?.content).toBe('PARTIAL2')
    expect(list().indexOf(live!)).toBeGreaterThan(list().indexOf(users[0]))
  })

  it('暂存流式行插入所属轮内，不越过下一轮用户消息', () => {
    messagesStore.set({ byConv: { c1: turns(100, 7, STALE) } })
    startPendingTurn('c1', '新问题', 'PARTIAL2')
    prependOlderMessages('c1', backend(turns(1, 6, STALE)), 'shift')

    restoreConversationMessages(
      'c1',
      backend([
        ...turns(100, 7, STALE),
        ...extraTurn(114, '新问题', 'PARTIAL'),
        ...extraTurn(116, '后续问题', 'NEXT'),
      ]),
      { adoptDraft: false },
    )

    const live = list().find((m) => m.streaming)
    const nextUser = list().find((m) => m.content === '后续问题')
    expect(live?.content).toBe('PARTIAL2')
    expect(nextUser).toBeTruthy()
    expect(list().indexOf(live!)).toBeLessThan(list().indexOf(nextUser!))
  })

  it('内容已被窗口内后端行覆盖的陈旧暂存行不重复回填', () => {
    const OLD = Date.now() - 3 * 60 * 60 * 1000
    messagesStore.set({ byConv: { c1: turns(100, 7, OLD) } })
    startPendingTurn('c1', '老问题', '旧输出', OLD)
    prependOlderMessages('c1', backend(turns(1, 6, OLD)), 'shift')

    restoreConversationMessages(
      'c1',
      backend([...turns(100, 7, OLD), ...extraTurn(114, '老问题', '旧输出')]),
      { adoptDraft: false },
    )

    expect(list().filter((m) => m.content === '老问题').length).toBe(1)
    expect(list().filter((m) => m.content === '旧输出').length).toBe(1)
  })

  it('上一轮的合成行保留在其所属轮之后，不越到最新轮之后', () => {
    messagesStore.set({ byConv: { c1: turns(100, 7, STALE) } })
    startPendingTurn('c1', '问题一', 'AAA')
    prependOlderMessages('c1', backend(turns(1, 6, STALE)), 'shift')
    expect(list().some((m) => m.content === '问题一')).toBe(true)
    doneEventToStore({ type: 'done', content: 'AAA', conversation_id: 'c1' })

    const fresh = Date.now()
    startPendingTurn('c1', '问题二', 'BBB', fresh)
    restoreConversationMessages('c1', backend(turns(100, 7, STALE)), { adoptDraft: false })

    expect(list().some((m) => m.content === '问题一')).toBe(true)
    expect(list().some((m) => m.content === 'AAA')).toBe(true)
    expect(list().some((m) => m.content === '问题二')).toBe(true)
    expect(list().find((m) => m.streaming)?.content).toBe('BBB')
    expect(list().findIndex((m) => m.content === '问题一')).toBeLessThan(list().findIndex((m) => m.content === '问题二'))
  })
})
