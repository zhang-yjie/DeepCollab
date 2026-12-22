// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { Sidebar } from '../components/Sidebar'
import { apiFetch } from '../api'
import { readCollapsedProjects, readOptimizeOpen, resetBootstrapForTest, sessionStore } from '../store/session'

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

const ok = (body: unknown) => Promise.resolve({ ok: true, json: () => Promise.resolve(body) } as Response)

const conv = (id: string, title: string, projectId: string) => ({
  id,
  title,
  expertise: ['programming'],
  skill: '',
  mode: '',
  permission_mode: 'ask',
  cost_total: 0,
  tokens_total: 0,
  updated_at: '2026-10-13T10:00:00.000Z',
  created_at: '2026-10-13T10:00:00.000Z',
  project_id: projectId,
})

const PROJECTS = [
  { id: 'p1', name: 'proj-one', workspace: 'w1', scene: 'programming' },
  { id: 'p2', name: 'proj-two', workspace: 'w2', scene: 'programming' },
]

const CONVS = [conv('c1', '会话一', 'p1'), conv('c2', '会话二', 'p2')]

function mockApi() {
  vi.mocked(apiFetch).mockImplementation(((path: string) => {
    if (path === '/api/config') return ok({ roles: {}, providers: [], permission_mode: 'ask', scenes: {} })
    if (path === '/api/projects') return ok({ projects: PROJECTS })
    if (path === '/api/conversations') return ok({ conversations: CONVS })
    if (path === '/api/optimize/reports') return ok({ reports: [] })
    return ok({})
  }) as never)
}

const projRows = (root: HTMLElement) =>
  Array.from(root.querySelectorAll('.sb-proj-row')) as HTMLElement[]

const convsInProj = (root: HTMLElement, index: number) => {
  return root.querySelectorAll('.sb-proj')[index]?.querySelectorAll('.sb-conv').length ?? -1
}

const optHead = (root: HTMLElement) => root.querySelector('.sb-opt-head') as HTMLElement | null

const storedCollapsed = () => JSON.parse(localStorage.getItem('dc-collapsed-projects') || '[]') as string[]

async function renderSidebar() {
  const utils = render(<Sidebar onSwitchConv={vi.fn()} />)
  await waitFor(() => expect(utils.container.querySelectorAll('.sb-proj .sb-conv').length).toBeGreaterThan(0))
  return utils
}

async function restart() {
  cleanup()
  resetBootstrapForTest()
  sessionStore.set({
    collapsedProjects: readCollapsedProjects(),
    optimizeOpen: readOptimizeOpen(),
    conversationsLoading: false,
  })
  return renderSidebar()
}

beforeEach(() => {
  localStorage.clear()
  resetBootstrapForTest()
  mockApi()
  sessionStore.set({
    conversations: [],
    projects: PROJECTS.map((p) => ({ ...p, created_at: '', updated_at: '' })),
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
  localStorage.clear()
  vi.clearAllMocks()
})

describe('侧栏折叠状态持久化', () => {
  it('折叠项目后写入 localStorage，重载后该项目仍为折叠态', async () => {
    const { container } = await renderSidebar()
    expect(convsInProj(container, 0)).toBe(1)

    fireEvent.click(projRows(container)[0])
    await waitFor(() => expect(convsInProj(container, 0)).toBe(0))
    expect(storedCollapsed()).toEqual(['p1'])

    const restarted = await restart()
    expect(convsInProj(restarted.container, 0)).toBe(0)
    expect(convsInProj(restarted.container, 1)).toBe(1)
  })

  it('重新展开项目后清空记录，重载后该项目为展开态', async () => {
    const { container } = await renderSidebar()
    fireEvent.click(projRows(container)[0])
    await waitFor(() => expect(convsInProj(container, 0)).toBe(0))

    fireEvent.click(projRows(container)[0])
    await waitFor(() => expect(convsInProj(container, 0)).toBe(1))
    expect(storedCollapsed()).toEqual([])

    const restarted = await restart()
    expect(convsInProj(restarted.container, 0)).toBe(1)
  })

  it('点击非活动项目行能将其折叠，不被自动展开逻辑冲掉', async () => {
    const { container } = await renderSidebar()
    expect(convsInProj(container, 1)).toBe(1)

    fireEvent.click(projRows(container)[1])
    await waitFor(() => expect(convsInProj(container, 1)).toBe(0))
    expect(storedCollapsed()).toEqual(['p2'])
    expect(projRows(container)[1].className).toContain('sb-active')
  })

  it('切换会话导致 activeProjectId 变化时自动展开所属项目', async () => {
    const { container } = await renderSidebar()
    fireEvent.click(projRows(container)[1])
    await waitFor(() => expect(convsInProj(container, 1)).toBe(0))

    act(() => sessionStore.set({ activeProjectId: '' }))
    await waitFor(() => expect(convsInProj(container, 1)).toBe(0))

    act(() => sessionStore.set({ activeProjectId: 'p2' }))
    await waitFor(() => expect(convsInProj(container, 1)).toBe(1))
    expect(storedCollapsed()).toEqual([])
  })

  it('展开「系统优化」菜单后写入标记，重载后仍为展开态', async () => {
    const { container } = await renderSidebar()
    expect(optHead(container)?.getAttribute('aria-expanded')).toBe('false')
    expect(localStorage.getItem('dc-optimize-open')).toBeNull()

    fireEvent.click(optHead(container) as HTMLElement)
    await waitFor(() => expect(optHead(container)?.getAttribute('aria-expanded')).toBe('true'))
    expect(localStorage.getItem('dc-optimize-open')).toBe('1')

    const restarted = await restart()
    expect(optHead(restarted.container)?.getAttribute('aria-expanded')).toBe('true')
  })

  it('无存储记录时项目默认全部展开、「系统优化」默认收缩', async () => {
    const { container } = await renderSidebar()
    expect(convsInProj(container, 0)).toBe(1)
    expect(convsInProj(container, 1)).toBe(1)
    expect(optHead(container)?.getAttribute('aria-expanded')).toBe('false')
  })
})
