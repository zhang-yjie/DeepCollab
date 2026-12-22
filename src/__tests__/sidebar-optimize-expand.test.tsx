// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Sidebar } from '../components/Sidebar'
import { apiFetch } from '../api'
import { resetBootstrapForTest, sessionStore } from '../store/session'

vi.mock('../api', () => ({
  apiFetch: vi.fn(),
}))
vi.mock('../hooks/ws-manager', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  send: vi.fn(),
  getWsStatus: () => 'open',
  subscribeStatus: () => () => undefined,
  subscribeEvent: () => () => undefined,
}))

const OPT_ID = 'opt-1'

const ok = (body: unknown) => Promise.resolve({ ok: true, json: () => Promise.resolve(body) } as Response)

const optItem = {
  id: OPT_ID,
  title: '系统优化',
  expertise: ['programming'],
  updated_at: '2026-09-30T10:00:00.000Z',
  created_at: '2026-09-30T10:00:00.000Z',
  project_id: 'p1',
}

let reportsCalls = 0
let releaseLateReports: (() => void) | null = null

// 首次拉取返回空列表；此后（点击加号触发的重拉）保持 pending，用于断言「重拉返回前乐观行已就位」
function lateReports(): Promise<Response> {
  return new Promise<Response>((resolve) => {
    releaseLateReports = () => resolve({ ok: true, json: () => Promise.resolve({ reports: [optItem] }) } as Response)
  })
}

function mockApi() {
  vi.mocked(apiFetch).mockImplementation(((path: string) => {
    if (path === '/api/config') return ok({ roles: {}, providers: [], permission_mode: 'ask', scenes: {} })
    if (path === '/api/projects') {
      return ok({ projects: [{ id: 'p1', name: 'proj', workspace: 'w', scene: 'programming' }] })
    }
    if (path === '/api/conversations') return ok({ conversations: [] })
    if (path === '/api/optimize/reports') {
      reportsCalls += 1
      return reportsCalls === 1 ? ok({ reports: [] }) : lateReports()
    }
    if (path === '/api/optimize/new') {
      return ok({ ok: true, conversation_id: OPT_ID, project_id: 'p1', scene: '软件开发' })
    }
    return ok({})
  }) as never)
}

function renderSidebar() {
  const onSwitchConv = vi.fn((id: string) => {
    act(() => sessionStore.set({ activeConvId: id }))
  })
  const utils = render(<Sidebar onSwitchConv={onSwitchConv} />)
  return {
    onSwitchConv,
    container: utils.container,
    head: () => utils.container.querySelector('.sb-opt-head'),
    optRows: () => utils.container.querySelectorAll('.sb-opt-sec .sb-conv'),
  }
}

beforeEach(() => {
  localStorage.clear()
  resetBootstrapForTest()
  reportsCalls = 0
  releaseLateReports = null
  mockApi()
  sessionStore.set({
    conversations: [],
    projects: [{ id: 'p1', name: 'proj', workspace: 'w', scene: 'programming', created_at: '', updated_at: '' }],
    scenes: {},
    activeConvId: '',
    activeProjectId: 'p1',
    conversationsLoading: false,
    optimizeReportsVersion: 0,
    sidebarCollapsed: false,
    collapsedProjects: [],
    optimizeOpen: false,
  })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('侧栏「系统优化」菜单（v3.88）', () => {
  it('启动后系统优化菜单为收缩态：aria-expanded=false，且不渲染任何优化会话行', async () => {
    const { head, optRows } = renderSidebar()
    await waitFor(() => expect(reportsCalls).toBeGreaterThan(0))
    expect(head()?.getAttribute('aria-expanded')).toBe('false')
    expect(optRows()).toHaveLength(0)
    expect(screen.queryByText('暂无分析，点击聊天区「系统优化」按钮分析当前会话')).toBeNull()
  })

  it('点加号：菜单自动展开，新会话行立即渲染且带 sb-active 高亮（重拉返回后仍保持）', async () => {
    const { head, optRows, onSwitchConv, container } = renderSidebar()
    await waitFor(() => expect(reportsCalls).toBeGreaterThan(0))
    expect(head()?.getAttribute('aria-expanded')).toBe('false')

    await act(async () => {
      fireEvent.click(screen.getByLabelText('新建系统优化会话'))
    })

    await waitFor(() => expect(head()?.getAttribute('aria-expanded')).toBe('true'))
    expect(optRows()).toHaveLength(1)
    const row = container.querySelector('.sb-opt-sec .sb-conv') as HTMLElement
    expect(row.className).toContain('sb-active')
    expect(row.textContent).toContain('系统优化')
    expect(onSwitchConv).toHaveBeenCalledWith(OPT_ID)

    await act(async () => {
      releaseLateReports?.()
    })
    await waitFor(() => expect(container.querySelector('.sb-opt-sec .sb-conv')?.className).toContain('sb-active'))
    expect(optRows()).toHaveLength(1)
  })

  it('未打开项目时点加号：不发起创建请求，菜单保持收缩', async () => {
    act(() => sessionStore.set({ activeProjectId: '' }))
    const { head, optRows } = renderSidebar()
    await waitFor(() => expect(reportsCalls).toBeGreaterThan(0))

    await act(async () => {
      fireEvent.click(screen.getByLabelText('新建系统优化会话'))
    })

    expect(vi.mocked(apiFetch).mock.calls.some(([p]) => p === '/api/optimize/new')).toBe(false)
    expect(head()?.getAttribute('aria-expanded')).toBe('false')
    expect(optRows()).toHaveLength(0)
  })
})
