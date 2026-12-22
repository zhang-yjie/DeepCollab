// @vitest-environment jsdom
                                                 
                                                       
                                                      
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { FlowPanel } from '../components/FlowPanel'
import { pipelineStore } from '../store/pipeline'
import { sessionStore } from '../store/session'
import { messagesStore } from '../store/messages'
import { subtasksStore } from '../store/subtasks'

vi.mock('../hooks/ws-manager', () => ({ send: vi.fn() }))
import { send } from '../hooks/ws-manager'
const sendMock = vi.mocked(send)

const ROLE_META = { provider_id: 'deepseek', model: 'deepseek-v4', api_format: 'chat_completions' }
const ALL_META: Record<string, typeof ROLE_META> = {
  main: ROLE_META,
  expert: ROLE_META,
  worker: ROLE_META,
  subtask: ROLE_META,
  inspector: ROLE_META,
}

beforeEach(() => {
  sendMock.mockClear()
  act(() => {
    sessionStore.set({
      flowCollapsed: false,
      flowTab: 'prop',
      flowByConv: {},
      activeConvId: 'conv-lock-test',
      roleMeta: ALL_META,
    })
    pipelineStore.set({
      running: false,
      activeRole: 'main',
      confirm: null,
      planList: [],
    })
  })
})

afterEach(() => {
  cleanup()
})

                                  
function openRoleSection() {
  fireEvent.click(screen.getByRole('button', { name: /角色板块/ }))
}

describe('FlowPanel 角色板块任务执行中只读（v3.50.1）', () => {
  it('running=true：角色行全部 readonly、滑块与重置按钮禁用', () => {
    act(() => pipelineStore.set({ running: true }))
    render(<FlowPanel />)
    openRoleSection()
    const rows = Array.from(document.querySelectorAll('.role-effort-row'))
    expect(rows).toHaveLength(5)
    rows.forEach((el) => expect(el.className).toContain('readonly'))
    const sliders = screen.getAllByRole('slider') as HTMLInputElement[]
    expect(sliders).toHaveLength(5)
    sliders.forEach((s) => expect(s.disabled).toBe(true))
    const resetBtn = document.querySelector('.role-reset-btn') as HTMLButtonElement
    expect(resetBtn.disabled).toBe(true)
  })

  it('running=true：点击角色行不发出 set_role（回答角色不可切换）', () => {
    act(() => pipelineStore.set({ running: true }))
    render(<FlowPanel />)
    openRoleSection()
    fireEvent.click(screen.getByLabelText('指定大哥执行'))
    expect(sendMock).not.toHaveBeenCalled()
  })

  it('running=false：点击角色行正常发出 set_role', () => {
    render(<FlowPanel />)
    openRoleSection()
    fireEvent.click(screen.getByLabelText('指定大哥执行'))
    expect(sendMock).toHaveBeenCalledTimes(1)
    expect(sendMock).toHaveBeenCalledWith({
      type: 'set_role',
      role: 'main',
      conversation_id: 'conv-lock-test',
    })
  })

  it('等待确认（confirm 卡）时不锁定：可正常切换角色', () => {
    act(() => {
      pipelineStore.set({
        running: true,
        confirm: { message: '继续？', requirementConfirm: '', planList: [], mode: 'plan' },
      })
    })
    render(<FlowPanel />)
    openRoleSection()
    const rows = document.querySelectorAll('.role-effort-row')
    rows.forEach((el) => expect(el.className).not.toContain('readonly'))
  })
})

describe('FlowPanel 模式徽标（v3.85 固定 solo：徽标已移除）', () => {
  it('任何角色状态都不渲染模式徽标', () => {
    act(() => pipelineStore.set({ activeRole: 'worker', roleLocked: true }))
    render(<FlowPanel />)
    expect(document.querySelector('.role-mode-badge')).toBeNull()
    act(() => pipelineStore.set({ activeRole: 'main', roleLocked: false }))
    expect(document.querySelector('.role-mode-badge')).toBeNull()
  })
})

describe('FlowPanel 待办/活动流/过程记录（v3.52）', () => {
  beforeEach(() => {
    messagesStore.set({ byConv: {} })
    subtasksStore.set({ byId: {}, order: [] })
    sessionStore.set({ activeThinkingSegIds: [] })
  })

  it('v3.65：计划进度板块渲染步骤列表 + 进度条（plan/step_done 工具驱动）', () => {
    act(() => {
      pipelineStore.set({
        planList: [
          { id: 1, step: '任务一', done: true },
          { id: 2, step: '任务二', verifiable: '可验证', done: false },
        ],
      })
    })
    render(<FlowPanel />)
    expect(screen.getByText('计划进度')).toBeTruthy()
    expect(screen.getByText('任务一')).toBeTruthy()
    expect(screen.getByText('任务二')).toBeTruthy()
               
    expect(screen.getByText('1/2')).toBeTruthy()
                         
    const items = document.querySelectorAll('.plan-todo-item')
    expect(items).toHaveLength(2)
    expect(items[0].className).toContain('done')
    expect(items[1].className).not.toContain('done')
    expect(document.querySelector('.plan-todo-fill')?.getAttribute('style')).toContain('width: 50%')
  })

  it('v3.84 常驻：planList 为空 → 计划进度板块仍显示「暂无计划」占位', () => {
    act(() => pipelineStore.set({ planList: [] }))
    render(<FlowPanel />)
    expect(screen.getByText('计划进度')).toBeTruthy()
    expect(screen.getByText('暂无计划')).toBeTruthy()
    expect(document.querySelector('.plan-todo')).toBeTruthy()
    expect(document.querySelector('.plan-todo-bar')).toBeNull()
  })

  it('单一标记：完成即打钩，验收记录与失效记录都不再产生额外标记', () => {
    act(() => {
      pipelineStore.set({
        planList: [
          { id: 1, step: '已过测试未完成', verification: { status: 'verified' } },
          { id: 2, step: '完成且过测试', done: true, verification: { status: 'passed' } },
          { id: 3, step: '完成未过测试', done: true },
          { id: 4, step: '验收已失效', verification: { status: 'stale' } },
        ],
      })
    })
    render(<FlowPanel />)
    const items = document.querySelectorAll('.plan-todo-item')
    expect(items).toHaveLength(4)
    expect(Array.from(items).filter((el) => el.className.includes('verified'))).toHaveLength(0)
    expect(items[0].className).not.toContain('done')
    expect(items[1].className).toContain('done')
    expect(items[2].className).toContain('done')
    expect(items[3].className).not.toContain('done')
    expect(document.querySelector('.plan-todo-fill')?.getAttribute('style')).toContain('width: 50%')
    expect(screen.getByText('2/4')).toBeTruthy()
  })

  it('v3.66：全部完成 → 折叠归档（仅标题行，点击展开回顾）', () => {
    act(() => {
      pipelineStore.set({
        planList: [
          { id: 1, step: '任务一', done: true },
          { id: 2, step: '任务二', done: true },
        ],
      })
    })
    render(<FlowPanel />)
    expect(screen.getByText('计划 · 已全部完成')).toBeTruthy()
    expect(screen.getByText('2/2')).toBeTruthy()
                     
    expect(document.querySelector('.plan-todo-bar')).toBeNull()
    expect(screen.queryByText('任务一')).toBeNull()
                    
    fireEvent.click(screen.getByRole('button', { name: /计划已全部完成/ }))
    expect(screen.getByText('任务一')).toBeTruthy()
    expect(document.querySelector('.plan-todo-bar')).toBeTruthy()
  })

  it('v3.66：新计划替换已完成计划 → 自动展开（全完成态被打破）', () => {
    act(() => {
      pipelineStore.set({
        planList: [
          { id: 1, step: '旧任务', done: true },
          { id: 2, step: '旧任务二', done: true },
        ],
      })
    })
    render(<FlowPanel />)
          
    expect(document.querySelector('.plan-todo-bar')).toBeNull()
                     
    act(() => {
      pipelineStore.set({
        planList: [
          { id: 1, step: '新任务', done: false },
          { id: 2, step: '新任务二', done: false },
        ],
      })
    })
    expect(screen.getByText('计划进度')).toBeTruthy()
    expect(screen.getByText('新任务')).toBeTruthy()
    expect(document.querySelector('.plan-todo-bar')).toBeTruthy()
  })

  it('v3.67：运行中最后一步完成 → 面板自动折叠（可点击展开回顾）', () => {
    act(() => {
      pipelineStore.set({
        planList: [
          { id: 1, step: '任务一', done: true },
          { id: 2, step: '任务二', done: false },
        ],
      })
    })
    render(<FlowPanel />)
    expect(document.querySelector('.plan-todo-bar')).toBeTruthy()
    expect(screen.getByText('任务二')).toBeTruthy()
    // 最后一步完成（step_done 事件到达）→ 自动折叠
    act(() => {
      pipelineStore.set({
        planList: [
          { id: 1, step: '任务一', done: true },
          { id: 2, step: '任务二', done: true },
        ],
      })
    })
    expect(screen.getByText('计划 · 已全部完成')).toBeTruthy()
    expect(document.querySelector('.plan-todo-bar')).toBeNull()
    expect(screen.queryByText('任务一')).toBeNull()
    // 手动点击可展开回顾
    fireEvent.click(screen.getByRole('button', { name: /计划已全部完成/ }))
    expect(screen.getByText('任务一')).toBeTruthy()
    expect(document.querySelector('.plan-todo-bar')).toBeTruthy()
  })

  it('v3.67：运行中手动折叠后，中间步骤完成事件不强制展开', () => {
    act(() => {
      pipelineStore.set({
        planList: [
          { id: 1, step: '任务一', done: false },
          { id: 2, step: '任务二', done: false },
        ],
      })
    })
    render(<FlowPanel />)
    // 手动折叠
    fireEvent.click(screen.getByRole('button', { name: /计划进度/ }))
    expect(document.querySelector('.plan-todo-bar')).toBeNull()
    // 中间步骤完成事件到达（未全部完成，deps 未变）→ 保持折叠
    act(() => {
      pipelineStore.set({
        planList: [
          { id: 1, step: '任务一', done: true },
          { id: 2, step: '任务二', done: false },
        ],
      })
    })
    expect(document.querySelector('.plan-todo-bar')).toBeNull()
    expect(screen.queryByText('任务一')).toBeNull()
  })

  it('v3.53：无「过程记录」标题，直接显示三个标签页（思考过程/工具调用/子任务）', () => {
    messagesStore.set({
      byConv: {
        'conv-lock-test': [
          {
            id: 'm1', convId: 'conv-lock-test', role: 'main', content: '',
            streaming: true,
            flow: [{ kind: 'thinking', segId: 's1', role: 'main', text: '正在输出的思考', ts: 1 }],
            ts: 1,
          },
        ],
      },
    })
    render(<FlowPanel />)
    expect(screen.queryByText('过程记录')).toBeNull()
    expect(screen.getByRole('tab', { name: '思考' })).toBeTruthy()
    expect(screen.getByRole('tab', { name: '工具' })).toBeTruthy()
    expect(screen.getByRole('tab', { name: '子任务' })).toBeTruthy()
                             
    expect(screen.getByText('正在输出的思考')).toBeTruthy()
  })

  it('v3.53：思考过程页签只展示正在输出的思考段（历史已闭合思考段不显示）', () => {
    messagesStore.set({
      byConv: {
        'conv-lock-test': [
          {
            id: 'm1', convId: 'conv-lock-test', role: 'main', content: '第一轮正文',
            flow: [{ kind: 'thinking', segId: 's1', role: 'main', text: '历史思考一', done: true, ts: 1 }],
            ts: 1,
          },
          {
            id: 'm2', convId: 'conv-lock-test', role: 'main', content: '',
            streaming: true,
            flow: [{ kind: 'thinking', segId: 's2', role: 'expert', text: '当前正在输出', ts: 2 }],
            ts: 2,
          },
        ],
      },
    })
    render(<FlowPanel />)
    expect(screen.getByText('当前正在输出')).toBeTruthy()
    expect(screen.queryByText('历史思考一')).toBeNull()
  })

  it('v3.53：无正在输出的思考显示占位；切页签展示工具调用/子任务记录', () => {
    messagesStore.set({
      byConv: {
        'conv-lock-test': [
          {
            id: 'm1', convId: 'conv-lock-test', role: 'main', content: '正文',
            tools: [{ id: 't1', name: 'web_fetch', status: 'done', ts: 1 }],
            ts: 1,
          },
        ],
      },
    })
    subtasksStore.set({
      byId: {
        st1: { taskId: 'st1', title: '子任务甲', role: 'subtask', status: 'success', convId: 'conv-lock-test', resultSummary: 'ok', content: '', error: '', toolEvents: [], ts: 1 },
      },
      order: ['st1'],
    })
    render(<FlowPanel />)
                         
    expect(screen.getByText('暂无正在输出的思考内容')).toBeTruthy()
           
    fireEvent.click(screen.getByRole('tab', { name: /工具/ }))
    expect(screen.getByText('web_fetch')).toBeTruthy()
            
    fireEvent.click(screen.getByRole('tab', { name: /子任务/ }))
    expect(screen.getByText('子任务甲')).toBeTruthy()
  })

  it('v3.84 常驻：无任何过程内容 → 过程记录区仍显示三个页签与空态', () => {
    messagesStore.set({ byConv: { 'conv-lock-test': [] } })
    render(<FlowPanel />)
    expect(screen.getByRole('tab', { name: '思考' })).toBeTruthy()
    expect(screen.getByRole('tab', { name: '工具' })).toBeTruthy()
    expect(screen.getByRole('tab', { name: '子任务' })).toBeTruthy()
    expect(screen.getByText('暂无正在输出的思考内容')).toBeTruthy()
    expect(document.querySelector('.process-log')).toBeTruthy()
  })

  it('v3.83：思考段已开始但内容未流出 → 显示「思考中…」占位', () => {
    messagesStore.set({
      byConv: {
        'conv-lock-test': [
          {
            id: 'm1', convId: 'conv-lock-test', role: 'main', content: '',
            streaming: true,
            flow: [{ kind: 'thinking', segId: 's1', role: 'main', text: '', ts: 1 }],
            ts: 1,
          },
        ],
      },
    })
    render(<FlowPanel />)
    expect(screen.getByText('思考中…')).toBeTruthy()
  })

  it('v3.83：思考内容已流出 → 不显示「思考中…」占位', () => {
    messagesStore.set({
      byConv: {
        'conv-lock-test': [
          {
            id: 'm1', convId: 'conv-lock-test', role: 'main', content: '',
            streaming: true,
            flow: [{ kind: 'thinking', segId: 's1', role: 'main', text: '正在输出', ts: 1 }],
            ts: 1,
          },
        ],
      },
    })
    render(<FlowPanel />)
    expect(screen.queryByText('思考中…')).toBeNull()
    expect(screen.getByText('正在输出')).toBeTruthy()
  })

  it('v3.53：聊天区「思考过程」标签联动 → 展示对应历史段并落在思考页签', () => {    messagesStore.set({
      byConv: {
        'conv-lock-test': [
          {
            id: 'm1', convId: 'conv-lock-test', role: 'main', content: '正文',
            flow: [{ kind: 'thinking', segId: 's1', role: 'main', text: '历史思考一', done: true, ts: 1 }],
            ts: 1,
          },
        ],
      },
    })
    act(() => sessionStore.set({ activeThinkingSegIds: ['s1'] }))
    render(<FlowPanel />)
                                    
    expect(screen.getByText('历史思考一')).toBeTruthy()
    expect(screen.getByRole('tab', { name: '思考' }).className).toContain('active')
  })

  it('v3.53：子任务按会话隔离——只显示当前会话的子任务', () => {
    subtasksStore.set({
      byId: {
        st1: { taskId: 'st1', title: '本会话子任务', role: 'subtask', status: 'success', convId: 'conv-lock-test', resultSummary: 'ok', content: '', error: '', toolEvents: [], ts: 1 },
        st2: { taskId: 'st2', title: '他会话子任务', role: 'subtask', status: 'success', convId: 'other-conv', resultSummary: 'ok', content: '', error: '', toolEvents: [], ts: 2 },
      },
      order: ['st1', 'st2'],
    })
    render(<FlowPanel />)
                                       
    fireEvent.click(screen.getByRole('tab', { name: /子任务/ }))
    expect(screen.getByText('本会话子任务')).toBeTruthy()
    expect(screen.queryByText('他会话子任务')).toBeNull()
                       
    expect(screen.getByRole('tab', { name: /子任务/ }).textContent).toContain('1')
  })
})

describe('FlowPanel 用户消息页签 + 点击锚定（v3.91）', () => {
  beforeEach(() => {
    messagesStore.set({ byConv: {} })
    subtasksStore.set({ byId: {}, order: [] })
    sessionStore.set({ activeThinkingSegIds: [] })
  })

  it('用户消息页签展示 turnIndex 全量轮次（含未加载进窗口的），点击回调 onLocateMessage(msgId)', () => {
    const onLocateMessage = vi.fn()
    render(
      <FlowPanel
        onLocateMessage={onLocateMessage}
        turnIndex={[
          { id: '101', snippet: '最早的请求' },
          { id: '980', snippet: '最近一轮请求' },
        ]}
      />,
    )
    fireEvent.click(screen.getByRole('tab', { name: /对话/ }))
    expect(screen.getByText('最早的请求')).toBeTruthy()
    expect(screen.getByText('最近一轮请求')).toBeTruthy()
    fireEvent.click(screen.getByText('最早的请求').closest('li') as HTMLElement)
    expect(onLocateMessage).toHaveBeenCalledTimes(1)
    expect(onLocateMessage).toHaveBeenCalledWith('101')
    // v3.94：编号隐藏——序号与聊天区可见位置对不上（索引含窗口外全量轮次）
    expect(screen.queryByText('#1')).toBeNull()
    expect(screen.queryByText('#2')).toBeNull()
  })

  it('turnIndex 为空时回退展示当前窗口内 user 消息（不含 assistant/system）', () => {
    messagesStore.set({
      byConv: {
        'conv-lock-test': [
          { id: '1', convId: 'conv-lock-test', role: 'user', content: '窗口内的用户消息', ts: 1 },
          { id: '2', convId: 'conv-lock-test', role: 'main', content: '助手回复', ts: 2 },
          { id: '3', convId: 'conv-lock-test', role: 'system', content: '系统消息', ts: 3 },
        ],
      },
    })
    render(<FlowPanel />)
    fireEvent.click(screen.getByRole('tab', { name: /对话/ }))
    expect(screen.getByText('窗口内的用户消息')).toBeTruthy()
    expect(screen.queryByText('助手回复')).toBeNull()
    expect(screen.queryByText('系统消息')).toBeNull()
  })

  it('无任何用户消息 → 显示「暂无用户消息」占位', () => {
    render(<FlowPanel />)
    fireEvent.click(screen.getByRole('tab', { name: /对话/ }))
    expect(screen.getByText('暂无用户消息')).toBeTruthy()
  })
})
