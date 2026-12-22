// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { SideChatPanel } from '../components/SideChatPanel'
import { messagesStore } from '../store/messages'
import {
  setSideChatTools,
  sideChatEventToStore,
  sideChatStore,
  stopSideChatTurn,
} from '../store/sidechat'
import { send } from '../hooks/ws-manager'

vi.mock('../hooks/ws-manager', () => ({ send: vi.fn(() => true) }))

function seedTurn() {
  sideChatStore.set({
    convId: 'c1',
    busy: false,
    input: '',
    turns: [
      {
        id: 'r1',
        question: '你为什么这样判断',
        answer: '侧边结论',
        reasoning: '先看主会话草稿',
        status: 'done',
        error: '',
        role: 'main',
        model: 'm1',
        anchorMsgId: 7,
        elapsedMs: 900,
        ts: Date.now(),
      },
    ],
  })
}

describe('SideChatPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    messagesStore.set({ byConv: {} })
    setSideChatTools(false)
    localStorage.removeItem('dc-side-chat-tools')
    seedTurn()
  })

  afterEach(() => {
    cleanup()
  })

  it('在右侧面板内渲染，不套抽屉遮罩也不出现关闭按钮', () => {
    const { container } = render(<SideChatPanel convId="c1" />)
    expect(container.querySelector('.fp-side')).toBeTruthy()
    expect(document.querySelector('.drawer-backdrop')).toBeNull()
    expect(document.querySelector('.drawer')).toBeNull()
    expect(screen.queryByRole('button', { name: '关闭' })).toBeNull()
  })

  it('展示问答，思考与正文分区渲染', () => {
    render(<SideChatPanel convId="c1" />)
    expect(screen.getByText('你为什么这样判断')).toBeTruthy()
    expect(screen.getByText('侧边结论')).toBeTruthy()
    expect(screen.queryByText(/只读窗口/)).toBeNull()
    const think = document.querySelector('.side-chat-think')
    expect(think?.textContent).toContain('先看主会话草稿')
    expect(think?.parentElement?.querySelector('.side-chat-a')?.textContent).toBe('侧边结论')
  })

  it('无历史提问时显示空态占位', () => {
    sideChatStore.set({ convId: 'c1', busy: false, input: '', turns: [] })
    render(<SideChatPanel convId="c1" />)
    expect(screen.getByText('请问有什么可以帮您')).toBeTruthy()
  })

  it('输入问题后提问，下发 side_chat 并写入轮次，不触碰主会话消息', () => {
    const before = messagesStore.get().byConv['c1']?.length ?? 0
    render(<SideChatPanel convId="c1" />)
    fireEvent.change(screen.getByPlaceholderText(/问点什么/), { target: { value: '这个判断站得住吗' } })
    fireEvent.click(screen.getByRole('button', { name: '发送消息' }))
    expect(vi.mocked(send)).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'side_chat', conversation_id: 'c1' })
    )
    const turns = sideChatStore.get().turns
    expect(turns[turns.length - 1]?.question).toBe('这个判断站得住吗')
    expect(messagesStore.get().byConv['c1']?.length ?? 0).toBe(before)
    expect(screen.queryByText('带入主对话')).toBeNull()
  })

  it('工具开关默认关闭，提问下发 tools=false', () => {
    render(<SideChatPanel convId="c1" />)
    expect((screen.getByLabelText('工具') as HTMLInputElement).checked).toBe(false)
    fireEvent.change(screen.getByPlaceholderText(/问点什么/), { target: { value: '默认关' } })
    fireEvent.click(screen.getByRole('button', { name: '发送消息' }))
    expect(vi.mocked(send)).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'side_chat', conversation_id: 'c1', tools: false })
    )
  })

  it('勾选工具开关后下发 tools=true 并写入 localStorage', () => {
    render(<SideChatPanel convId="c1" />)
    fireEvent.click(screen.getByLabelText('工具'))
    expect((screen.getByLabelText('工具') as HTMLInputElement).checked).toBe(true)
    fireEvent.change(screen.getByPlaceholderText(/问点什么/), { target: { value: '带工具' } })
    fireEvent.click(screen.getByRole('button', { name: '发送消息' }))
    expect(vi.mocked(send)).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'side_chat', conversation_id: 'c1', tools: true })
    )
    expect(localStorage.getItem('dc-side-chat-tools')).toBe('1')
  })

  it('输入框沿用主聊天外壳：外壳内含输入框、重置上下文与发送按钮', () => {
    const { container } = render(<SideChatPanel convId="c1" />)
    const shell = container.querySelector('.side-chat-input .ia-shell')
    expect(shell).toBeTruthy()
    expect(shell?.querySelector('textarea')).toBeTruthy()
    expect(shell?.querySelector('.clear-ctx-btn')).toBeTruthy()
    expect(shell?.querySelector('.send-btn')).toBeTruthy()
    expect(shell?.querySelector('.clear-ctx-btn')?.getAttribute('aria-label')).toBe('重置上下文')
  })

  it('重置上下文按钮位于工具栏右侧、紧邻发送按钮', () => {
    const { container } = render(<SideChatPanel convId="c1" />)
    expect(container.querySelector('.ia-toolbar .iat-left')).toBeNull()
    const right = container.querySelector('.ia-toolbar .iat-right')
    expect(right).toBeTruthy()
    const labels = Array.from(right?.querySelectorAll('button') ?? []).map((b) =>
      b.getAttribute('aria-label'),
    )
    expect(labels).toEqual(['重置上下文', '发送消息'])
  })

  it('重置上下文只清本窗口问答，不影响主会话消息', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'm1', role: 'user', content: '主会话' } as never] } })
    render(<SideChatPanel convId="c1" />)
    fireEvent.click(screen.getByRole('button', { name: '重置上下文' }))
    expect(sideChatStore.get().turns).toHaveLength(0)
    expect(messagesStore.get().byConv['c1']).toHaveLength(1)
    expect(screen.getByText('请问有什么可以帮您')).toBeTruthy()
  })

  it('重置后下一次咨询的上下文只剩当前提问，与主对话对齐', () => {
    render(<SideChatPanel convId="c1" />)
    fireEvent.click(screen.getByRole('button', { name: '重置上下文' }))
    fireEvent.change(screen.getByPlaceholderText(/问点什么/), { target: { value: '重新开始' } })
    fireEvent.click(screen.getByRole('button', { name: '发送消息' }))
    const sent = vi.mocked(send).mock.calls[0][0] as { messages: { role: string; content: string }[] }
    expect(sent.messages).toEqual([{ role: 'user', content: '重新开始' }])
  })

  it('运行中显示停止按钮，点击后轮次置为已停止并下发 side_chat_stop', () => {
    sideChatStore.set({
      convId: 'c1',
      busy: true,
      input: '',
      turns: [
        {
          id: 'r-run',
          question: '还在跑',
          answer: '部分结论',
          reasoning: '',
          status: 'running',
          error: '',
          role: '',
          model: '',
          anchorMsgId: 0,
          elapsedMs: 0,
          ts: Date.now(),
        },
      ],
    })
    render(<SideChatPanel convId="c1" />)
    fireEvent.click(screen.getByRole('button', { name: '停止当前咨询' }))
    expect(vi.mocked(send)).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'side_chat_stop', conversation_id: 'c1', req_id: 'r-run' })
    )
    expect(sideChatStore.get().turns[0].status).toBe('stopped')
    expect(sideChatStore.get().busy).toBe(false)
    expect(screen.getByText('已停止')).toBeTruthy()
  })

  it('停止后迟到的增量与回包不再改写已停止的轮次', () => {
    sideChatStore.set({
      convId: 'c1',
      busy: true,
      input: '',
      turns: [
        {
          id: 'r-run',
          question: '还在跑',
          answer: '部分结论',
          reasoning: '',
          status: 'running',
          error: '',
          role: '',
          model: '',
          anchorMsgId: 0,
          elapsedMs: 0,
          ts: Date.now(),
        },
      ],
    })
    stopSideChatTurn('r-run')
    sideChatEventToStore({ type: 'side_chat_delta', req_id: 'r-run', kind: 'content', delta: '追加' })
    sideChatEventToStore({ type: 'side_chat_done', req_id: 'r-run', content: '完整答案' })
    const turn = sideChatStore.get().turns[0]
    expect(turn.status).toBe('stopped')
    expect(turn.answer).toBe('部分结论')
    expect(sideChatStore.get().busy).toBe(false)
  })
})
