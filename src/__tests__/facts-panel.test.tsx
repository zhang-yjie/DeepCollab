// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { FlowPanel } from '../components/FlowPanel'
import { FactsPanel, type MemoryItem } from '../components/FactsPanel'
import { sessionStore } from '../store/session'
import { pipelineStore } from '../store/pipeline'
import { messagesStore } from '../store/messages'
import { subtasksStore } from '../store/subtasks'
import { apiFetch } from '../api'
import { subscribeEvent } from '../hooks/ws-manager'
import { confirmDialog, toast } from '../store/dialog'

vi.mock('../api', () => ({ apiFetch: vi.fn() }))
vi.mock('../hooks/ws-manager', () => ({ send: vi.fn(), subscribeEvent: vi.fn(() => () => {}) }))
vi.mock('../store/dialog', () => ({
  confirmDialog: vi.fn(() => Promise.resolve(true)),
  toast: vi.fn(),
}))

const apiFetchMock = vi.mocked(apiFetch)
const confirmMock = vi.mocked(confirmDialog)
const subscribeMock = vi.mocked(subscribeEvent)

const GLOBAL_ITEM: MemoryItem = {
  id: 'g1', kind: 'fact', subject: '全局主题', content: '全局事实内容', scope: 'global',
  status: 'active', project_id: null, project_name: null, conversation_id: 'c1',
  source_type: 'user', source_id: 'c1', confidence: 0.8, importance: 0.6, created_at: 1, updated_at: 2,
}
const PROJECT_ITEM: MemoryItem = {
  id: 'p1', kind: 'fact', subject: '项目主题', content: '项目事实内容', scope: 'project',
  status: 'active', project_id: 'proj-1', project_name: '演示项目', conversation_id: 'c1',
  source_type: 'user', source_id: 'c1', confidence: 0.8, importance: 0.6, created_at: 1, updated_at: 3,
}
const PENDING_ITEM: MemoryItem = {
  id: 'w1', kind: 'fact', subject: '候选主题', content: '候选事实内容', scope: 'project',
  status: 'pending', project_id: 'proj-1', project_name: '演示项目', conversation_id: 'c1',
  source_type: 'llm_extract', source_id: 'c1', confidence: 0.6, importance: 0.5, created_at: 1, updated_at: 4,
}

function okJson(confirmed: MemoryItem[] = [], pending: MemoryItem[] = []) {
  return { ok: true, json: async () => ({ ok: true, confirmed, pending }) } as Response
}

beforeEach(() => {
  vi.clearAllMocks()
  apiFetchMock.mockResolvedValue(okJson([GLOBAL_ITEM, PROJECT_ITEM], [PENDING_ITEM]))
  subscribeMock.mockImplementation(((
    _t: string,
    fn: () => void,
    _e: boolean,
  ) => {
    ;(subscribeMock as unknown as { __fn?: () => void }).__fn = fn
    return () => undefined
  }) as unknown as typeof subscribeEvent)
  sessionStore.set({
    flowCollapsed: false,
    flowTab: 'prop',
    flowByConv: {},
    activeConvId: 'c1',
    activeThinkingSegIds: [],
  })
  pipelineStore.set({ running: false, activeRole: 'main', confirm: null, planList: [] })
  messagesStore.set({ byConv: {} })
  subtasksStore.set({ byId: {}, order: [] })
})

afterEach(() => {
  cleanup()
})

describe('FlowPanel 事实页签', () => {
  it('渲染「事实」页签按钮，点击切换并挂载 FactsPanel（发起数据加载）', async () => {
    render(<FlowPanel />)
    const tabBtn = screen.getByRole('button', { name: '事实' })
    expect(tabBtn).toBeTruthy()
    fireEvent.click(tabBtn)
    expect(sessionStore.get().flowTab).toBe('facts')
    await waitFor(() => expect(apiFetchMock).toHaveBeenCalledWith(expect.stringContaining('/api/memory-items')))
    expect(screen.getByText('已确认事实')).toBeTruthy()
  })
})

describe('FactsPanel 已确认事实', () => {
  it('按服务端顺序渲染：全局在前、项目在后（scope 下拉区分）', async () => {
    render(<FactsPanel convId="c1" />)
    await screen.findByText('全局主题')
    const selects = Array.from(document.querySelectorAll('.ft-tag-select')).map((el) => (el as HTMLSelectElement).value)
    expect(selects).toEqual(['global', 'project'])
    expect(screen.getByText('项目事实内容')).toBeTruthy()
  })

  it('切换 scope 下拉：直接调用 PUT 更新作用域', async () => {
    render(<FactsPanel convId="c1" />)
    await screen.findByText('全局主题')
    fireEvent.change(screen.getAllByLabelText('事实作用域')[0], { target: { value: 'project' } })
    await waitFor(() => {
      expect(apiFetchMock).toHaveBeenCalledWith(
        '/api/memory-items/g1',
        expect.objectContaining({ method: 'PUT', body: expect.stringContaining('"scope":"project"') }),
      )
    })
  })

  it('编辑保存：修改后调用 PUT 并刷新', async () => {
    render(<FactsPanel convId="c1" />)
    await screen.findByText('全局主题')
    fireEvent.click(screen.getAllByLabelText('编辑事实')[0])
    fireEvent.change(screen.getByLabelText('编辑内容'), { target: { value: '修改后的事实' } })
    fireEvent.click(screen.getByLabelText('保存修改'))
    await waitFor(() => {
      expect(apiFetchMock).toHaveBeenCalledWith(
        '/api/memory-items/g1',
        expect.objectContaining({ method: 'PUT' }),
      )
    })
  })

  it('编辑态 scope 下拉改动随保存提交', async () => {
    render(<FactsPanel convId="c1" />)
    await screen.findByText('全局主题')
    fireEvent.click(screen.getAllByLabelText('编辑事实')[0])
    fireEvent.change(screen.getByLabelText('编辑作用域'), { target: { value: 'project' } })
    fireEvent.click(screen.getByLabelText('保存修改'))
    await waitFor(() => {
      expect(apiFetchMock).toHaveBeenCalledWith(
        '/api/memory-items/g1',
        expect.objectContaining({ method: 'PUT', body: expect.stringContaining('"scope":"project"') }),
      )
    })
  })

  it('删除：确认后调用 DELETE（confirmDialog 返回 true）', async () => {
    confirmMock.mockResolvedValue(true)
    render(<FactsPanel convId="c1" />)
    await screen.findByText('全局主题')
    fireEvent.click(screen.getAllByLabelText('删除事实')[0])
    await waitFor(() => {
      expect(confirmMock).toHaveBeenCalled()
      expect(apiFetchMock).toHaveBeenCalledWith('/api/memory-items/g1', { method: 'DELETE' })
    })
  })

  it('自定义新增：展开表单提交 POST 且内容非空校验', async () => {
    render(<FactsPanel convId="c1" />)
    await screen.findByText('全局主题')
    fireEvent.click(screen.getByLabelText('新增事实'))
    fireEvent.change(screen.getByPlaceholderText('事实内容'), { target: { value: '手写的新事实' } })
    fireEvent.click(screen.getByText('添加'))
    await waitFor(() => {
      expect(apiFetchMock).toHaveBeenCalledWith(
        '/api/memory-items',
        expect.objectContaining({
          method: 'POST',
          body: expect.stringContaining('手写的新事实'),
        }),
      )
    })
  })
})

describe('FactsPanel 待确认事实', () => {
  it('候选行不可编辑（无输入框），可切换标签（全局/项目）', async () => {
    render(<FactsPanel convId="c1" />)
    await screen.findByText('候选主题')
    expect(screen.queryByLabelText('编辑内容')).toBeNull()
    const scopeSelect = screen.getByLabelText('候选作用域')
    expect((scopeSelect as HTMLSelectElement).value).toBe('project')
    fireEvent.change(scopeSelect, { target: { value: 'global' } })
    expect((screen.getByLabelText('候选作用域') as HTMLSelectElement).value).toBe('global')
  })

  it('确认候选调用 /confirm（带当前标签 scope）', async () => {
    render(<FactsPanel convId="c1" />)
    await screen.findByText('候选主题')
    fireEvent.change(screen.getByLabelText('候选作用域'), { target: { value: 'global' } })
    fireEvent.click(screen.getByLabelText('确认候选'))
    await waitFor(() => {
      expect(apiFetchMock).toHaveBeenCalledWith(
        '/api/memory-items/w1/confirm',
        expect.objectContaining({
          method: 'POST',
          body: expect.stringContaining('"scope":"global"'),
        }),
      )
    })
  })

  it('取消候选调用 /reject', async () => {
    confirmMock.mockResolvedValue(true)
    render(<FactsPanel convId="c1" />)
    await screen.findByText('候选主题')
    fireEvent.click(screen.getByLabelText('取消候选'))
    await waitFor(() => {
      expect(apiFetchMock).toHaveBeenCalledWith('/api/memory-items/w1/reject', { method: 'POST' })
    })
  })

  it('一键清空：确认后调用 /reject-all 并携带 conversation_id', async () => {
    confirmMock.mockResolvedValue(true)
    render(<FactsPanel convId="c1" />)
    await screen.findByText('候选主题')
    fireEvent.click(screen.getByLabelText('清空全部待确认'))
    await waitFor(() => {
      expect(confirmMock).toHaveBeenCalledWith(expect.objectContaining({ title: '清空全部待确认' }))
      expect(apiFetchMock).toHaveBeenCalledWith(
        '/api/memory-items/reject-all',
        expect.objectContaining({
          method: 'POST',
          body: expect.stringContaining('"conversation_id":"c1"'),
        }),
      )
    })
  })

  it('无待确认候选时不渲染清空按钮', async () => {
    apiFetchMock.mockResolvedValue(okJson([GLOBAL_ITEM], []))
    render(<FactsPanel convId="c1" />)
    await screen.findByText('全局主题')
    expect(screen.queryByLabelText('清空全部待确认')).toBeNull()
  })

  it('fact_candidates WS 事件触发列表刷新', async () => {
    render(<FactsPanel convId="c1" />)
    await screen.findByText('候选主题')
    apiFetchMock.mockClear()
    act(() => {
      ;(subscribeMock as unknown as { __fn?: () => void }).__fn?.()
    })
    await waitFor(() => expect(apiFetchMock).toHaveBeenCalledWith(expect.stringContaining('/api/memory-items')))
    expect(toast).not.toHaveBeenCalled()
  })
})
