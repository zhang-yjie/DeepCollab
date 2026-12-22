// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, waitFor } from '@testing-library/react'
import { MessageGroup } from '../components/MessageGroup'
import { groupMessages } from '../lib/groupMessages'
import App from '../App'
import { sessionStore } from '../store/session'
import { pipelineStore } from '../store/pipeline'
import { messagesStore } from '../store/messages'
import type { ChatMessage } from '../store/messages'

const msg = (id: string, role: ChatMessage['role'], extra: Partial<ChatMessage> = {}): ChatMessage => ({
  id,
  convId: 'c1',
  role,
  content: `内容${id}`,
  ts: 1,
  ...extra,
})

const renderGroup = (messages: ChatMessage[]) => {
  render(
    <MessageGroup
      group={groupMessages(messages)[0]}
      copiedId={null}
      onCopy={() => {}}
      onOpenDrawer={() => {}}
    />,
  )
  return () => document.querySelectorAll('.msg-header').length
}

describe('连续同角色消息角色头合并', () => {
  afterEach(() => cleanup())

  it('同角色 assistant 连续消息仅首条渲染角色头', () => {
    const count = renderGroup([msg('u1', 'user'), msg('1', 'main'), msg('2', 'main'), msg('3', 'main')])
    expect(count()).toBe(1)
  })

  it('角色不同时不合并，各自渲染角色头', () => {
    const count = renderGroup([msg('u1', 'user'), msg('1', 'main'), msg('2', 'expert')])
    expect(count()).toBe(2)
  })

  it('中间插入 system 或卡片消息时不合并', () => {
    const count = renderGroup([
      msg('u1', 'user'),
      msg('1', 'main'),
      msg('s1', 'system'),
      msg('2', 'main'),
    ])
    expect(count()).toBe(2)
    cleanup()
    const count2 = renderGroup([
      msg('u1', 'user'),
      msg('1', 'main'),
      msg('c1', 'main', { card: 'plan', cardId: 'p1' }),
      msg('2', 'main'),
    ])
    expect(count2()).toBe(2)
  })
})

describe('复制按钮只出现在轮次末尾（中间 AI 消息不显示）', () => {
  afterEach(() => cleanup())

  const copiesIn = () => {
    const groups = document.querySelectorAll('[data-msg-group]')
    return Array.from(groups).map((g) => ({
      ids: Array.from(g.querySelectorAll('[data-msg-id]')).map((el) => el.getAttribute('data-msg-id')),
      copyIds: Array.from(g.querySelectorAll('[aria-label="复制消息内容"]')).map(
        (el) => el.closest('[data-msg-id]')?.getAttribute('data-msg-id'),
      ),
    }))
  }

  const renderGroups = (messages: ChatMessage[]) => {
    render(
      <>
        {groupMessages(messages).map((g, i) => (
          <MessageGroup key={g.id} group={g} groupIndex={i} copiedId={null} onCopy={() => {}} onOpenDrawer={() => {}} />
        ))}
      </>,
    )
  }

  it('一轮内中间 AI 消息无复制按钮，仅最后一条 AI 消息保留', () => {
    renderGroups([msg('u1', 'user'), msg('1', 'main'), msg('2', 'expert'), msg('3', 'main')])
    const [g] = copiesIn()
    expect(g.copyIds).toEqual(['u1', '3'])
  })

  it('用户消息始终保留复制按钮', () => {
    renderGroups([msg('u1', 'user'), msg('1', 'main')])
    const [g] = copiesIn()
    expect(g.copyIds).toEqual(['u1', '1'])
  })

  it('轮次以卡片结尾时，最后一条非卡片 AI 消息保留复制按钮', () => {
    renderGroups([
      msg('u1', 'user'),
      msg('1', 'main'),
      msg('c1', 'main', { card: 'review', cardId: 'r1' }),
    ])
    const [g] = copiesIn()
    expect(g.copyIds).toEqual(['u1', '1'])
  })

  it('末尾消息流式中时，中间 AI 消息同样无复制按钮', () => {
    renderGroups([msg('u1', 'user'), msg('1', 'main'), msg('2', 'main', { streaming: true })])
    const [g] = copiesIn()
    expect(g.copyIds).toEqual(['u1'])
  })
})

type Json = Record<string, unknown>
const row = (id: number, role: string): Json => ({
  id,
  role,
  content: `内容${id}`,
  msg_type: 'normal',
  source: 'direct',
  speaker: role,
})

let detail: Json = {}

vi.mock('../api', () => ({
  apiFetch: vi.fn(async (path: string) => {
    if (path.includes('/messages/index')) {
      return { ok: true, json: async () => ({ conv_id: 'conv-run', turns: [] }) }
    }
    if (path.includes('/messages')) {
      return { ok: true, json: async () => detail }
    }
    return { ok: true, json: async () => ({}) }
  }),
}))
vi.mock('../hooks/ws-manager', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  send: vi.fn(),
  getWsStatus: () => 'open',
  subscribeStatus: () => () => undefined,
  subscribeEvent: () => () => undefined,
}))

beforeAll(() => {
  ;(window as unknown as { electronAPI?: Record<string, unknown> }).electronAPI = {
    winIsMaximized: vi.fn(async () => false),
    onMaximizedChanged: vi.fn(() => () => undefined),
    winMinimize: vi.fn(),
    winMaximizeToggle: vi.fn(),
    winClose: vi.fn(),
    logToFile: vi.fn(),
  }
  Element.prototype.scrollTo = Element.prototype.scrollTo || vi.fn()
})

beforeEach(() => {
  act(() => {
    sessionStore.set({ activeConvId: 'conv-run' })
    pipelineStore.set({ running: false, confirm: null })
    messagesStore.set({ byConv: {} })
  })
})

const baseDetail = (): Json => ({
  conv_id: 'conv-run',
  messages: [row(1, 'user'), row(2, 'assistant')],
  has_more: false,
  mode: '',
  gate: '',
  cost_total: 0,
  plan_list: [],
  active_role: '',
  role_locked: false,
  confirm_kind: '',
  requirement_confirm: '',
  need_split: false,
})

describe('turn_running 恢复运行态', () => {
  afterEach(() => cleanup())

  it('turn_done=false 且 mode 为空、turn_running=true → 恢复 running（停止按钮）', async () => {
    detail = { ...baseDetail(), turn_done: false, abort_reason: '', turn_running: true }
    render(<App />)
    await waitFor(() => expect(pipelineStore.get().running).toBe(true))
  })

  it('turn_done=true → running 保持 false（发送按钮）', async () => {
    detail = { ...baseDetail(), turn_done: true, abort_reason: '', turn_running: false }
    render(<App />)
    await waitFor(() => expect(messagesStore.get().byConv['conv-run']?.length ?? 0).toBeGreaterThan(0))
    expect(pipelineStore.get().running).toBe(false)
  })
})
