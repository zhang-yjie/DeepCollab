import { beforeEach, describe, expect, it } from 'vitest'
import {
  clearConversationMessages,
  doneEventToStore,
  messagesStore,
  restoreConversationMessages,
  startStreamingMessage,
  streamingEventToStore,
  toolEventToStore,
  type ChatMessage,
} from './messages'

const CONV = 'c1'
const NOW = Date.now()
// 超过 SYNC_MATCH_MS（10 分钟）的时间戳：模拟「切回会话时本地合成行已超出匹配窗口」
const OLD = NOW - 20 * 60 * 1000

function list(): ChatMessage[] {
  return messagesStore.get().byConv[CONV] ?? []
}

function history(count: number, ts = OLD): ChatMessage[] {
  const out: ChatMessage[] = []
  let id = 100
  for (let i = 0; i < count; i++) {
    out.push({ id: String(id++), convId: CONV, role: 'user', content: `hist-u${i}`, ts })
    out.push({ id: String(id++), convId: CONV, role: 'main', content: `hist-a${i}`, ts })
  }
  return out
}

function backendOf(rows: ChatMessage[]): Array<Record<string, unknown>> {
  return rows.map((m) => ({
    id: m.id,
    role: m.role === 'user' ? 'user' : 'assistant',
    speaker: m.role === 'user' ? 'user' : 'main',
    msg_type: 'normal',
    content: m.content,
    ts: m.ts,
  }))
}

describe('clientId 驱动的本地合成行认领', () => {
  beforeEach(() => {
    clearConversationMessages(CONV)
    messagesStore.set({ byConv: {} })
  })

  it('k1 新建流式占位行的 clientId 等于该行 id，返回值等于该 id', () => {
    const id = startStreamingMessage(CONV)
    expect(id).toBeTruthy()
    const live = list().find((m) => m.streaming)
    expect(live).toBeTruthy()
    expect(live!.id).toBe(id)
    expect(live!.clientId).toBe(id)
    expect(live!.clientId).toBe(live!.id)
  })

  it('k2 接口行 client_msg_id 映射为 clientId；字段缺失不报错且无 clientId', () => {
    restoreConversationMessages(CONV, [
      { id: '10', role: 'user', msg_type: 'normal', content: '问题', client_msg_id: 'u-abc' },
      { id: '11', role: 'assistant', speaker: 'main', msg_type: 'normal', content: '回答' },
    ])
    const withCid = list().find((m) => m.id === '10')
    const without = list().find((m) => m.id === '11')
    expect(withCid).toBeTruthy()
    expect(withCid!.clientId).toBe('u-abc')
    expect(without).toBeTruthy()
    expect(without!.clientId).toBeUndefined()
  })

  it('k3 超窗口本地乐观用户行与流式占位行按 clientId 被后端行认领，无重复无残留', () => {
    const hist = history(2)
    messagesStore.set({
      byConv: {
        [CONV]: [
          ...hist,
          { id: 'u-k3', clientId: 'u-k3', convId: CONV, role: 'user', content: '超窗口问题', ts: OLD, optimistic: true },
          { id: 'm-k3', clientId: 'm-k3', convId: CONV, role: 'main', content: '超窗口回答', streaming: true, ts: OLD },
        ],
      },
    })

    restoreConversationMessages(CONV, [
      ...backendOf(hist),
      { id: '110', role: 'user', msg_type: 'normal', content: '超窗口问题', ts: OLD, client_msg_id: 'u-k3' },
      { id: '111', role: 'assistant', speaker: 'main', msg_type: 'normal', content: '超窗口回答', ts: OLD, client_msg_id: 'm-k3' },
    ])

    const l = list()
    expect(l.some((m) => m.id === 'u-k3')).toBe(false)
    expect(l.some((m) => m.id === 'm-k3')).toBe(false)
    expect(l.filter((m) => m.content === '超窗口问题').length).toBe(1)
    expect(l.filter((m) => m.content === '超窗口回答').length).toBe(1)
    expect(l.find((m) => m.content === '超窗口问题')!.id).toBe('110')
    expect(l.find((m) => m.content === '超窗口回答')!.id).toBe('111')
  })

  it('k4 @角色消息：本地剥前缀、后端带前缀，同 clientId 即认领，不产生两条用户消息', () => {
    messagesStore.set({
      byConv: {
        [CONV]: [
          { id: 'u-k4', clientId: 'u-k4', convId: CONV, role: 'user', content: '帮我做X', ts: NOW, optimistic: true },
        ],
      },
    })

    restoreConversationMessages(CONV, [
      { id: '20', role: 'user', msg_type: 'normal', content: '@worker 帮我做X', ts: NOW, client_msg_id: 'u-k4' },
    ])

    const users = list().filter((m) => m.role === 'user')
    expect(users.length).toBe(1)
    expect(users[0].id).toBe('20')
    expect(users[0].content).toBe('@worker 帮我做X')
    expect(list().some((m) => m.id === 'u-k4')).toBe(false)
  })

  it('k5 本地 streaming 行遇同 clientId 已定稿后端行被吸收，不重复', () => {
    const hist = history(1)
    messagesStore.set({
      byConv: {
        [CONV]: [
          ...hist,
          { id: 'm-k5', clientId: 'm-k5', convId: CONV, role: 'main', content: '流式正文', streaming: true, ts: NOW },
        ],
      },
    })

    restoreConversationMessages(CONV, [
      ...backendOf(hist),
      { id: '102', role: 'assistant', speaker: 'main', msg_type: 'normal', content: '流式正文', ts: NOW, client_msg_id: 'm-k5' },
    ])

    const l = list()
    expect(l.some((m) => m.streaming)).toBe(false)
    expect(l.filter((m) => m.content === '流式正文').length).toBe(1)
    expect(l.find((m) => m.content === '流式正文')!.id).toBe('102')
  })

  it('k6 本地 streaming 行遇同 clientId 草稿行被保留，不重复且流式内容不丢', () => {
    const hist = history(1)
    messagesStore.set({
      byConv: {
        [CONV]: [
          ...hist,
          { id: 'm-k6', clientId: 'm-k6', convId: CONV, role: 'main', content: '流式正文', streaming: true, ts: NOW },
        ],
      },
    })

    restoreConversationMessages(
      CONV,
      [
        ...backendOf(hist),
        { id: '41', role: 'assistant', speaker: 'main', msg_type: 'draft', content: '', reasoning_content: '部分思考', ts: NOW, client_msg_id: 'm-k6' },
      ],
      { adoptDraft: true },
    )

    const l = list()
    const streaming = l.filter((m) => m.streaming)
    expect(streaming.length).toBe(1)
    expect(streaming[0].id).toBe('m-k6')
    expect(streaming[0].content).toBe('流式正文')
    expect(l.some((m) => m.id === '41')).toBe(false)
  })

  it('k7a done 带 msg_id 且窗口无该数字行：流式行 id 提升为数字 id，不新建 done- 合成行', () => {
    const id = startStreamingMessage(CONV)
    expect(id).toBeTruthy()
    streamingEventToStore({ type: 'token', delta: '正文A', conversation_id: CONV })

    doneEventToStore({ type: 'done', content: '正文A', conversation_id: CONV, msg_id: 9001 })

    const l = list()
    expect(l.some((m) => m.streaming)).toBe(false)
    expect(l.some((m) => m.id.startsWith('done-'))).toBe(false)
    expect(l.some((m) => m.id === id!)).toBe(false)
    expect(l.length).toBe(1)
    const row = l.find((m) => m.id === '9001')
    expect(row).toBeTruthy()
    expect(row!.content).toBe('正文A')
  })

  it('k7b done 带 msg_id 且窗口已有该数字行：合并为一行并保留思考/工具块', () => {
    restoreConversationMessages(CONV, [
      { id: '9002', role: 'assistant', speaker: 'main', msg_type: 'normal', content: '', ts: NOW },
    ])
    startStreamingMessage(CONV, { seg_id: 's7', role: 'main' })
    streamingEventToStore({ type: 'reasoning', delta: '思考B', seg_id: 's7', conversation_id: CONV })
    toolEventToStore({ type: 'tool_event', name: 'web_fetch', tool_call_id: 't1', status: 'done', conversation_id: CONV })
    streamingEventToStore({ type: 'token', delta: '正文B', conversation_id: CONV })

    doneEventToStore({ type: 'done', content: '最终B', conversation_id: CONV, msg_id: 9002 })

    const l = list()
    expect(l.length).toBe(1)
    const row = l[0]
    expect(row.id).toBe('9002')
    expect(row.streaming).toBeFalsy()
    expect(row.content).toBe('最终B')
    expect((row.flow ?? []).length).toBeGreaterThan(0)
    expect((row.tools ?? []).length).toBe(1)
  })

  it('k8 无 clientId 的合成行仍按内容匹配认领：时间接近或内容已被后端行覆盖，均不重复显示', () => {
    messagesStore.set({
      byConv: {
        [CONV]: [
          { id: 'u-k8', convId: CONV, role: 'user', content: '老问题', ts: NOW, optimistic: true },
          { id: 'u-k8b', convId: CONV, role: 'user', content: '老问题2', ts: OLD, optimistic: true },
        ],
      },
    })

    restoreConversationMessages(CONV, [
      { id: '50', role: 'user', msg_type: 'normal', content: '老问题', ts: NOW },
      { id: '51', role: 'user', msg_type: 'normal', content: '老问题2', ts: NOW },
    ])

    const l = list()
    // 时间接近 → 被前端数字行认领，合成行消失
    expect(l.some((m) => m.id === 'u-k8')).toBe(false)
    expect(l.filter((m) => m.content === '老问题').length).toBe(1)
    expect(l.find((m) => m.content === '老问题')!.id).toBe('50')
    // 超出匹配窗口但内容已被后端行覆盖 → 同样认领（回归：切回会话不得重复显示同一问题）
    expect(l.some((m) => m.id === 'u-k8b')).toBe(false)
    expect(l.filter((m) => m.content === '老问题2').length).toBe(1)
    expect(l.find((m) => m.content === '老问题2')!.id).toBe('51')
  })
})
