// @vitest-environment jsdom
                                              
                                              
                              
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MessageItem } from '../components/MessageItem'
import type { ChatMessage } from '../store/messages'
import { subtasksStore } from '../store/subtasks'

function mk(over: Partial<ChatMessage>): ChatMessage {
  return { id: 'm1', convId: 'c1', role: 'main', content: '正文内容', ts: Date.now(), ...over }
}

const baseProps = {
  copiedId: null as string | null,
  onCopy: () => {},
  onSupplement: () => {},
  onOpenDrawer: () => {},
}

afterEach(() => cleanup())

beforeEach(() => {
  subtasksStore.set({ byId: {}, order: [] })
})

describe('MessageItem 复制按钮位置（v3.44.1：下一行、靠近头像方向）', () => {
  it('AI 消息：按钮在 .msg-body 之后（下一行，CSS 左对齐靠头像方向）', () => {
    const { container } = render(<MessageItem m={mk({})} {...baseProps} />)
    const msg = container.firstChild as HTMLElement
    const copy = screen.getByLabelText('复制消息内容')
    const body = msg.querySelector('.msg-body') as HTMLElement
    expect(msg.children[0]).toBe(body)
    expect(msg.children[1]).toBe(copy)
  })

  it('用户消息：按钮在 .msg-body 之后（下一行，CSS 右对齐靠头像方向）', () => {
    const { container } = render(<MessageItem m={mk({ role: 'user' })} {...baseProps} />)
    const msg = container.firstChild as HTMLElement
    const copy = screen.getByLabelText('复制消息内容')
    const body = msg.querySelector('.msg-body') as HTMLElement
    expect(msg.children[0]).toBe(body)
    expect(msg.children[1]).toBe(copy)
  })

  it('system 消息：按钮在 .msg-body 之后（无头像，正文下方）', () => {
    const { container } = render(<MessageItem m={mk({ role: 'system', kind: 'error' })} {...baseProps} />)
    const msg = container.firstChild as HTMLElement
    const copy = screen.getByLabelText('复制消息内容')
    const body = msg.querySelector('.msg-body') as HTMLElement
    expect(msg.children[0]).toBe(body)
    expect(msg.children[1]).toBe(copy)
  })

  it('streaming 中不渲染复制按钮（显示等待态文案…）', () => {
    render(<MessageItem m={mk({ streaming: true, content: '' })} {...baseProps} />)
    expect(screen.queryByLabelText('复制消息内容')).toBeNull()
    expect(screen.getByText('思考中…')).toBeTruthy()
    expect(screen.queryByText('等待中…')).toBeNull()
  })

  it('v3.46.3：无 flow 且正文已有内容（streaming）→ 不显示思考中…（正文=输出中信号）', () => {
    render(<MessageItem m={mk({ streaming: true, content: '正文已经输出一半' })} {...baseProps} />)
    expect(screen.queryByText('思考中…')).toBeNull() // 边输出正文不显示思考中
    expect(screen.getByText('正文已经输出一半')).toBeTruthy()
  })

  it('空内容不渲染复制按钮', () => {
    render(<MessageItem m={mk({ content: '' })} {...baseProps} />)
    expect(screen.queryByLabelText('复制消息内容')).toBeNull()
  })

  it('卡片消息（review）不渲染复制按钮', () => {
    render(<MessageItem m={mk({ card: 'review', cardId: 'r1', content: '摘要' })} {...baseProps} />)
    expect(screen.queryByLabelText('复制消息内容')).toBeNull()
  })

  it('subtask 卡片消息不渲染（早退 null）', () => {
    const { container } = render(<MessageItem m={mk({ card: 'subtask', cardId: 't1' })} {...baseProps} />)
    expect(container.firstChild).toBeNull()
  })

  it('已复制态：按钮带 copied class 与 ✓ 图标', () => {
    render(<MessageItem m={mk({})} {...baseProps} copiedId="m1" />)
    const copy = screen.getByLabelText('复制消息内容')
    expect(copy.className).toContain('copied')
    expect(copy.querySelector('path')?.getAttribute('d')).toContain('2.5 8.5')
  })
})

                                        
describe('MessageItem 因果链 flow（v3.46）', () => {
  const flowMsg = (flow: ChatMessage['flow']): ChatMessage =>
    mk({ flow, streaming: true })

  it('思考段进行中（未 done）→等待态标签，正文段照常渲染', () => {
    render(<MessageItem
      m={flowMsg([
        { kind: 'thinking', segId: 'seg-1', role: 'main', text: '分析中', ts: 1 },
        { kind: 'text', text: '第一段正文', ts: 2 },
      ])}
      {...baseProps}
    />)
                                       
    expect(screen.getByText('思考中…')).toBeTruthy()
    expect(screen.getByText('第一段正文')).toBeTruthy()
  })

  it('思考段完成（done）→「思考过程」可点击按钮；正文分隔的两组思考各自渲染', () => {
    render(<MessageItem
      m={flowMsg([
        { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考一', done: true, ts: 1 },
        { kind: 'text', text: '正文一', ts: 2 },
        { kind: 'thinking', segId: 'seg-2', role: 'expert', text: '思考二', done: true, ts: 3 },
        { kind: 'text', text: '正文二', ts: 4 },
      ])}
      {...baseProps}
    />)
    const btns = screen.getAllByLabelText('查看思考过程')
    expect(btns.length).toBe(2)                 
    expect(screen.getByText('正文一')).toBeTruthy()
    expect(screen.getByText('正文二')).toBeTruthy()
  })

  it('v3.47：正文前的相邻思考段合并为一个「思考过程」按钮', () => {
    render(<MessageItem
      m={flowMsg([
        { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考一', done: true, ts: 1 },
        { kind: 'thinking', segId: 'seg-2', role: 'expert', text: '思考二', done: true, ts: 2 },
        { kind: 'thinking', segId: 'seg-3', role: 'main', text: '思考三', done: true, ts: 3 },
        { kind: 'text', text: '最终正文', ts: 4 },
      ])}
      {...baseProps}
    />)
    const btns = screen.getAllByLabelText('查看思考过程')
    expect(btns.length).toBe(1)             
    expect(screen.getByText('最终正文')).toBeTruthy()
  })

  it('v3.47：合并组中仍有未闭合段且流式中 → 显示等待态文案', () => {
    render(<MessageItem
      m={flowMsg([
        { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考一', done: true, ts: 1 },
        { kind: 'thinking', segId: 'seg-2', role: 'main', text: '思考二', ts: 2 },
      ])}
      {...baseProps}
    />)
                                       
    expect(screen.getByText('思考中…')).toBeTruthy()
    expect(screen.queryByLabelText('查看思考过程')).toBeNull()
  })

  it('无 flow 的旧消息：不渲染思考标签（只显示正文，v3.30 行为）', () => {
    render(<MessageItem m={mk({ thinking: '旧思考' })} {...baseProps} />)
    expect(screen.queryByLabelText('查看思考过程')).toBeNull()
    expect(screen.getByText('正文内容')).toBeTruthy()
  })

  it('v3.52：思考组是 flow 最后一组且消息仍流式（正文未开始/工具间隙）→ 等待态而非思考过程', () => {
    render(<MessageItem
      m={flowMsg([
        { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考已闭合', done: true, ts: 1 },
      ])}
      {...baseProps}
    />)
                                              
                                                  
    expect(screen.getByText('等待中…')).toBeTruthy()
    expect(screen.queryByLabelText('查看思考过程')).toBeNull()
  })

  it('已结束思考组后跟空正文段（正文增量未到）→ 仍显示等待态，不显示思考过程按钮', () => {
    render(<MessageItem
      m={flowMsg([
        { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考已闭合', done: true, ts: 1 },
        { kind: 'text', text: '', ts: 2 },
      ])}
      {...baseProps}
    />)
    expect(screen.getByText('等待中…')).toBeTruthy()
    expect(screen.queryByLabelText('查看思考过程')).toBeNull()
  })

  it('v3.52：思考组后已有正文段（正文开始输出）→ 显示思考过程按钮', () => {
    render(<MessageItem
      m={flowMsg([
        { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考已闭合', done: true, ts: 1 },
        { kind: 'text', text: '正文输出中', ts: 2 },
      ])}
      {...baseProps}
    />)
    expect(screen.getByLabelText('查看思考过程')).toBeTruthy()
    expect(screen.getByText('正文输出中')).toBeTruthy()
  })

  it('v3.52：消息已定稿（streaming=false）→ 最后思考组显示思考过程按钮', () => {
    render(<MessageItem
      m={mk({
        flow: [
          { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考已闭合', done: true, ts: 1 },
        ],
        streaming: false,
      })}
      {...baseProps}
    />)
    expect(screen.getByLabelText('查看思考过程')).toBeTruthy()
  })

  it('v3.53/v3.56：流式消息有 running 工具 → 等待态显示「工具调用中 · 工具名 · 时长」', () => {
    render(<MessageItem
      m={mk({ streaming: true, content: '', tools: [{ id: 't1', name: 'web_fetch', status: 'running', ts: Date.now() }] })}
      {...baseProps}
    />)
    expect(screen.getByText(/工具调用中 · web_fetch/)).toBeTruthy()
    expect(screen.queryByText('思考中…')).toBeNull()
  })

  it('v3.53/v3.56：思考段已闭合但正文未开始 + running 工具 → 「工具调用中 · 工具名」', () => {
    render(<MessageItem
      m={mk({
        streaming: true,
        content: '',
        flow: [{ kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考完毕', done: true, ts: 1 }],
        tools: [{ id: 't1', name: 'web_fetch', status: 'running', ts: Date.now() }],
      })}
      {...baseProps}
    />)
    expect(screen.getByText(/工具调用中 · web_fetch/)).toBeTruthy()
  })

  it('v3.53：有子任务正在执行 → 等待态显示「任务执行中…」', () => {
    act(() => {
      subtasksStore.set({
        byId: {
          st1: { taskId: 'st1', title: '子任务甲', role: 'subtask', status: 'running', convId: 'c1', resultSummary: '', content: '', error: '', toolEvents: [], ts: 1 },
        },
        order: ['st1'],
      })
    })
    render(<MessageItem m={mk({ streaming: true, content: '' })} {...baseProps} />)
    expect(screen.getByText('任务执行中…')).toBeTruthy()
    expect(screen.queryByText('思考中…')).toBeNull()
  })

  it('v3.53：他会话子任务 running 不影响本消息起始占位词（仍「思考中…」）', () => {
    act(() => {
      subtasksStore.set({
        byId: {
          st1: { taskId: 'st1', title: '他会话子任务', role: 'subtask', status: 'running', convId: 'other-conv', resultSummary: '', content: '', error: '', toolEvents: [], ts: 1 },
        },
        order: ['st1'],
      })
    })
    render(<MessageItem m={mk({ streaming: true, content: '' })} {...baseProps} />)
    expect(screen.getByText('思考中…')).toBeTruthy()
    expect(screen.queryByText('任务执行中…')).toBeNull()
  })
})

                                                           
describe('MessageItem 正文段后停顿检测（v3.55）', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  const textEndFlow: ChatMessage['flow'] = [
    { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考完毕', done: true, ts: 1 },
    { kind: 'text', text: '正文输出中', ts: 2 },
  ]

  it('正文滚动中（1.5s 内）不显示等待标签；停顿 1.5s 后显示「等待中…」', () => {
    vi.useFakeTimers()
    render(<MessageItem m={mk({ flow: textEndFlow, streaming: true })} {...baseProps} />)
    expect(screen.queryByText('等待中…')).toBeNull() // 滚动中不显示
    act(() => { vi.advanceTimersByTime(1500) })
    expect(screen.getByText('等待中…')).toBeTruthy() // 停顿超阈值 → 显示
  })

  it('新 token 到达 → 标签立即消失并重新计时；再次停顿 1.5s 后重新显示', () => {
    vi.useFakeTimers()
    const { rerender } = render(<MessageItem m={mk({ flow: textEndFlow, streaming: true })} {...baseProps} />)
    act(() => { vi.advanceTimersByTime(1500) })
    expect(screen.getByText('等待中…')).toBeTruthy()
                                  
    rerender(<MessageItem
      m={mk({
        flow: [
          { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考完毕', done: true, ts: 1 },
          { kind: 'text', text: '正文输出中更多', ts: 3 },
        ],
        streaming: true,
      })}
      {...baseProps}
    />)
    expect(screen.queryByText('等待中…')).toBeNull() // 立即隐藏
    act(() => { vi.advanceTimersByTime(1000) })
    expect(screen.queryByText('等待中…')).toBeNull() // 未到阈值
    act(() => { vi.advanceTimersByTime(500) })
    expect(screen.getByText('等待中…')).toBeTruthy() // 重新显示
  })

  it('正文段后消息定稿（streaming=false）→ 不显示等待标签', () => {
    vi.useFakeTimers()
    render(<MessageItem m={mk({ flow: textEndFlow, streaming: false })} {...baseProps} />)
    act(() => { vi.advanceTimersByTime(2000) })
    expect(screen.queryByText('等待中…')).toBeNull()
    expect(screen.getByLabelText('查看思考过程')).toBeTruthy() // 思考段正常显示「思考过程」按钮
  })

  it('有 running 工具 → 停顿后显示「工具调用中 · 工具名 · 时长」（活动文案保留）', () => {
    vi.useFakeTimers()
    render(<MessageItem
      m={mk({
        flow: [{ kind: 'text', text: '正文已输出', ts: 1 }],
        streaming: true,
        tools: [{ id: 't1', name: 'web_fetch', status: 'running', ts: Date.now() }],
      })}
      {...baseProps}
    />)
    expect(screen.queryByText(/工具调用中/)).toBeNull()          
    act(() => { vi.advanceTimersByTime(1500) })
    expect(screen.getByText(/工具调用中 · web_fetch/)).toBeTruthy()              
  })
})

                                                            
describe('MessageItem 工具调用中时长与失联兜底（v3.56）', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('时长随 tick 递增（5s → 8s）', () => {
    vi.useFakeTimers()
    render(<MessageItem
      m={mk({
        streaming: true,
        content: '',
        tools: [{ id: 't1', name: 'command', status: 'running', ts: Date.now() - 5000 }],
      })}
      {...baseProps}
    />)
    expect(screen.getByText(/工具调用中 · command · 5s/)).toBeTruthy()
    act(() => { vi.advanceTimersByTime(3000) })
    expect(screen.getByText(/工具调用中 · command · 8s/)).toBeTruthy()
  })

  it('running 超过 TOOL_STALL_MS（10 分钟）无结果事件 → 失联回落「等待中…」', () => {
    vi.useFakeTimers()
    render(<MessageItem
      m={mk({
        streaming: true,
        content: '',
        tools: [{ id: 't1', name: 'command', status: 'running', ts: Date.now() - 10 * 60 * 1000 - 1000 }],
      })}
      {...baseProps}
    />)
    expect(screen.queryByText(/工具调用中/)).toBeNull()             
    expect(screen.getByText('等待中…')).toBeTruthy() // 回落等待中
  })

  it('失联后 done 事件迟到（工具状态修正）→ 恢复等待判定（不再挂工具调用中）', () => {
    vi.useFakeTimers()
    const { rerender } = render(<MessageItem
      m={mk({
        streaming: true,
        content: '',
        tools: [{ id: 't1', name: 'command', status: 'running', ts: Date.now() - 10 * 60 * 1000 - 1000 }],
      })}
      {...baseProps}
    />)
    expect(screen.getByText('等待中…')).toBeTruthy()
                                                    
    rerender(<MessageItem
      m={mk({
        streaming: true,
        content: '',
        tools: [{ id: 't1', name: 'command', status: 'done', ts: Date.now() }],
      })}
      {...baseProps}
    />)
    expect(screen.queryByText(/工具调用中/)).toBeNull()
    expect(screen.getByText('等待中…')).toBeTruthy()
  })
})

describe('MessageItem 历史消息思考流渲染（interrupted 恢复不再空白）', () => {
  it('历史消息带 thinking → 渲染可展开的思考块，展开可见思考内容', () => {
    render(<MessageItem m={mk({ thinking: '先分析依赖再改代码' })} {...baseProps} />)
    const tag = screen.getByLabelText('查看历史思考过程')
    expect(tag).toBeTruthy()
    expect(screen.queryByText('先分析依赖再改代码')).toBeNull()
    act(() => { fireEvent.click(tag) })
    expect(screen.getByText('先分析依赖再改代码')).toBeTruthy()
  })

  it('content 为空且只有 thinking 的历史消息（interrupted）→ 有思考块、无空气泡正文', () => {
    const { container } = render(<MessageItem m={mk({ content: '', thinking: '被打断前的思考' })} {...baseProps} />)
    expect(screen.getByLabelText('查看历史思考过程')).toBeTruthy()
    expect(container.querySelector('.msg-content')).toBeNull()
  })

  it('content 与 thinking 都有的历史消息 → 思考块与正文同时渲染', () => {
    render(<MessageItem m={mk({ thinking: '思考内容' })} {...baseProps} />)
    expect(screen.getByLabelText('查看历史思考过程')).toBeTruthy()
    expect(screen.getByText('正文内容')).toBeTruthy()
  })

  it('流式消息不受影响：streaming + thinking 不渲染历史思考块', () => {
    render(<MessageItem m={mk({ streaming: true, thinking: '流式思考', content: '' })} {...baseProps} />)
    expect(screen.queryByLabelText('查看历史思考过程')).toBeNull()
  })

  it('流式消息有 flow → 走 FlowSegments 分支，不渲染历史思考块', () => {
    render(<MessageItem
      m={mk({ streaming: true, flow: [{ kind: 'thinking', text: '流式思考段', ts: Date.now() }] })}
      {...baseProps}
    />)
    expect(screen.queryByLabelText('查看历史思考过程')).toBeNull()
  })
})

describe('MessageItem 空正文段不切分思考组（多轮工具循环胶囊堆叠修复）', () => {
  const th = (segId: string): NonNullable<ChatMessage['flow']>[number] =>
    ({ kind: 'thinking', segId, role: 'main', text: `思考 ${segId}`, done: true, ts: 1 })

  it('相邻思考段之间夹空正文段 → 合并为一颗「思考过程」按钮，正文块只剩一个', () => {
    const { container } = render(<MessageItem
      m={mk({
        streaming: false,
        flow: [
          th('s1'),
          { kind: 'text', text: '', ts: 2 },
          th('s2'),
          { kind: 'text', text: '正文内容', ts: 3 },
        ],
      })}
      {...baseProps}
    />)
    expect(screen.getAllByLabelText('查看思考过程').length).toBe(1)
    expect(screen.getByText('正文内容')).toBeTruthy()
    expect(container.querySelectorAll('.msg-content').length).toBe(1)
  })

  it('纯空白正文段（换行与空格）同样不切组', () => {
    render(<MessageItem
      m={mk({
        streaming: false,
        flow: [
          th('s1'),
          { kind: 'text', text: '\n  \n', ts: 2 },
          th('s2'),
          { kind: 'text', text: '正文内容', ts: 3 },
        ],
      })}
      {...baseProps}
    />)
    expect(screen.getAllByLabelText('查看思考过程').length).toBe(1)
    expect(screen.getByText('正文内容')).toBeTruthy()
  })

  it('流式中思考段结尾（末尾空正文段）→ 合并为一颗并显示等待态，不显示「思考过程」按钮', () => {
    render(<MessageItem
      m={mk({
        streaming: true,
        flow: [th('s1'), { kind: 'text', text: '', ts: 2 }, th('s2')],
      })}
      {...baseProps}
    />)
    expect(screen.queryByLabelText('查看思考过程')).toBeNull()
    expect(screen.getByText('等待中…')).toBeTruthy()
  })

  it('flow 仅由空正文段构成 → 不渲染正文块', () => {
    const { container } = render(<MessageItem
      m={mk({ streaming: false, content: '', flow: [{ kind: 'text', text: '', ts: 1 }] })}
      {...baseProps}
    />)
    expect(container.querySelector('.msg-content')).toBeNull()
  })
})

describe('MessageItem 思考段之外无正文段时的正文兜底（纯思考泄漏收尾不再空白）', () => {
  const leakFlow: ChatMessage['flow'] = [
    { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考一', done: true, ts: 1 },
    { kind: 'thinking', segId: 'seg-2', role: 'main', text: '思考二', done: true, ts: 2 },
  ]

  it('flow 只有思考段、content 非空 → 正文照常渲染（修复前整段丢弃）', () => {
    const { container } = render(<MessageItem
      m={mk({
        streaming: false,
        content: '兜底正文',
        flow: leakFlow,
      })}
      {...baseProps}
    />)
    expect(screen.getByLabelText('查看思考过程')).toBeTruthy()
    expect(screen.getByText('兜底正文')).toBeTruthy()
    expect(container.querySelectorAll('.msg-content').length).toBe(1)
  })

  it('flow 已有非空正文段 → content 不重复渲染（全文只出现一次）', () => {
    const { container } = render(<MessageItem
      m={mk({
        streaming: false,
        content: '正文内容',
        flow: [
          { kind: 'thinking', segId: 'seg-1', role: 'main', text: '思考一', done: true, ts: 1 },
          { kind: 'text', text: '正文内容', ts: 2 },
        ],
      })}
      {...baseProps}
    />)
    expect(screen.getAllByText('正文内容').length).toBe(1)
    expect(container.querySelectorAll('.msg-content').length).toBe(1)
  })

  it('flow 只有思考段、content 为空 → 不渲染空气泡正文', () => {
    const { container } = render(<MessageItem
      m={mk({ streaming: false, content: '', flow: leakFlow })}
      {...baseProps}
    />)
    expect(container.querySelector('.msg-content')).toBeNull()
  })
})

describe('MessageItem 发送失败操作（撤回/重发图标，仅最后一条用户消息）', () => {
  const failedUser = (over: Partial<ChatMessage> = {}): ChatMessage =>
    mk({ role: 'user', content: '没发出去的消息', sendFailed: true, ...over })

  it('最后一条用户消息且发送失败：复制与撤回/重发图标同处 .msg-actions 一行', () => {
    const onRetract = vi.fn()
    const onResend = vi.fn()
    const { container } = render(<MessageItem
      m={failedUser()}
      {...baseProps}
      isLastUser
      onRetract={onRetract}
      onResend={onResend}
    />)
    const msg = container.firstChild as HTMLElement
    const actions = msg.children[1] as HTMLElement
    expect(actions.className).toBe('msg-actions')
    const copy = screen.getByLabelText('复制消息内容')
    const retract = screen.getByLabelText('撤回这条消息')
    const resend = screen.getByLabelText('重发这条消息')
    expect(actions.children[0]).toBe(copy)
    expect(actions.children[1]).toBe(retract)
    expect(actions.children[2]).toBe(resend)
    expect(retract.className).toBe('msg-act')
    expect(resend.className).toBe('msg-act')
    expect(retract.textContent).toBe('')
    expect(resend.textContent).toBe('')
    fireEvent.click(retract)
    fireEvent.click(resend)
    expect(onRetract).toHaveBeenCalledTimes(1)
    expect(onResend).toHaveBeenCalledTimes(1)
    expect((onRetract.mock.calls[0][0] as ChatMessage).id).toBe('m1')
  })

  it('不是最后一条用户消息：不显示撤回/重发图标', () => {
    render(<MessageItem m={failedUser()} {...baseProps} />)
    expect(screen.queryByLabelText('撤回这条消息')).toBeNull()
    expect(screen.queryByLabelText('重发这条消息')).toBeNull()
  })

  it('发送成功（无 sendFailed）：不显示撤回/重发图标', () => {
    render(<MessageItem m={mk({ role: 'user', content: '成功消息' })} {...baseProps} isLastUser />)
    expect(screen.queryByLabelText('撤回这条消息')).toBeNull()
    expect(screen.queryByLabelText('重发这条消息')).toBeNull()
  })

  it('AI 消息即使带 sendFailed 也不显示撤回/重发图标', () => {
    render(<MessageItem m={mk({ sendFailed: true })} {...baseProps} isLastUser />)
    expect(screen.queryByLabelText('撤回这条消息')).toBeNull()
    expect(screen.queryByLabelText('重发这条消息')).toBeNull()
  })
})
