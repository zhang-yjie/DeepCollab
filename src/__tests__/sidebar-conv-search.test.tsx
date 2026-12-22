// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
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

const CONVS = [
  conv('c1', '修复登录 Bug', 'p1'),
  conv('c2', '整理打包脚本', 'p1'),
  conv('c3', '给工具栏加搜索框', 'p2'),
]

const ALL_TITLES = ['修复登录 Bug', '整理打包脚本', '给工具栏加搜索框']

const REPORT = {
  id: 'opt-1',
  title: '系统优化分析',
  expertise: ['programming'],
  updated_at: '2026-10-13T10:00:00.000Z',
  created_at: '2026-10-13T10:00:00.000Z',
  project_id: 'p1',
}

const PROJECTS = [
  { id: 'p1', name: 'proj-a', workspace: 'wa', scene: 'programming' },
  { id: 'p2', name: 'proj-b', workspace: 'wb', scene: 'programming' },
]

const newProjects: Array<Record<string, unknown>> = []
const newConvs: Array<ReturnType<typeof conv>> = []
let reports: unknown[] = [REPORT]

function mockApi() {
  vi.mocked(apiFetch).mockImplementation(((path: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    if (path === '/api/config') return ok({ roles: {}, providers: [], permission_mode: 'ask', scenes: {} })
    if (path === '/api/projects') {
      if (method === 'POST') {
        const proj = { id: 'p-new', name: 'proj-new', workspace: 'wn', scene: 'programming', already_exists: true }
        if (!newProjects.some((p) => p.id === proj.id)) newProjects.push(proj)
        return ok({ ok: true, project: proj })
      }
      return ok({ projects: [...PROJECTS, ...newProjects] })
    }
    if (path === '/api/conversations') {
      if (method === 'POST') {
        if (!newConvs.some((c) => c.id === 'c-new')) newConvs.push(conv('c-new', '新建的会话', 'p1'))
        return ok({ conversation_id: 'c-new' })
      }
      return ok({ conversations: [...CONVS, ...newConvs] })
    }
    if (path === '/api/optimize/new') {
      if (!reports.some((r) => (r as { id: string }).id === 'opt-new')) {
        reports = [...reports, { ...REPORT, id: 'opt-new', title: '系统优化' }]
      }
      return ok({ ok: true, conversation_id: 'opt-new', scene: '' })
    }
    if (path === '/api/optimize/reports') return ok({ reports })
    return ok({})
  }) as never)
}

async function renderSidebar() {
  const utils = render(<Sidebar onSwitchConv={vi.fn()} />)
  await waitFor(() => expect(utils.container.querySelectorAll('.sb-proj .sb-conv').length).toBe(3))
  return utils.container
}

const searchInput = (root: HTMLElement) => root.querySelector('.sb-search-input') as HTMLInputElement
const typeSearch = (root: HTMLElement, value: string) =>
  fireEvent.change(searchInput(root), { target: { value } })
const projTitles = (root: HTMLElement) =>
  Array.from(root.querySelectorAll('.sb-proj .sb-conv-title')).map((el) => el.textContent)
const optTitles = (root: HTMLElement) =>
  Array.from(root.querySelectorAll('.sb-opt-sec .sb-conv-title')).map((el) => el.textContent)
const projNames = (root: HTMLElement) =>
  Array.from(root.querySelectorAll('.sb-proj-name')).map((el) => el.textContent)

const win = window as unknown as { electronAPI?: Record<string, unknown> }

beforeEach(() => {
  localStorage.clear()
  resetBootstrapForTest()
  newProjects.length = 0
  newConvs.length = 0
  reports = [REPORT]
  mockApi()
  sessionStore.set({
    conversations: [],
    projects: PROJECTS.map((p) => ({ ...p, created_at: '', updated_at: '' })),
    scenes: {},
    activeConvId: '',
    activeProjectId: '',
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
  delete win.electronAPI
})

describe('侧栏会话搜索', () => {
  it('搜索框默认渲染且为空，全部会话可见且无命中计数', async () => {
    const container = await renderSidebar()
    expect(searchInput(container).value).toBe('')
    expect(projTitles(container).sort()).toEqual([...ALL_TITLES].sort())
    expect(container.querySelector('.sb-search-count')).toBeNull()
    expect(container.querySelectorAll('.sb-hit').length).toBe(0)
  })

  it('输入关键词只显示命中会话，关键词高亮且大小写不敏感', async () => {
    const container = await renderSidebar()
    typeSearch(container, 'BUG')
    await waitFor(() => expect(projTitles(container)).toEqual(['修复登录 Bug']))
    const hits = Array.from(container.querySelectorAll('.sb-proj .sb-hit')).map((el) => el.textContent)
    expect(hits).toEqual(['Bug'])
    expect(container.querySelector('.sb-search-count')?.textContent).toBe('1/4')
  })

  it('空格分隔多关键词按全部命中过滤', async () => {
    const container = await renderSidebar()
    typeSearch(container, '整理  脚本')
    await waitFor(() => expect(projTitles(container)).toEqual(['整理打包脚本']))
    typeSearch(container, '整理 登录')
    await waitFor(() => expect(projTitles(container).length).toBe(0))
  })

  it('命中会话所在项目自动展开，无命中项目整行隐藏', async () => {
    const container = await renderSidebar()
    const firstProjRow = () => container.querySelectorAll('.sb-proj-row')[0] as HTMLElement
    fireEvent.click(firstProjRow())
    await waitFor(() => expect(firstProjRow().className).toContain('sb-active'))
    await waitFor(() => expect(container.querySelectorAll('.sb-proj .sb-conv').length).toBe(1))
    typeSearch(container, '登录')
    await waitFor(() => expect(projTitles(container)).toEqual(['修复登录 Bug']))
    expect(container.querySelectorAll('.sb-proj-row').length).toBe(1)
    expect(container.querySelector('.sb-proj-name')?.textContent).toBe('proj-a')
    expect(container.querySelector('.sb-proj-count')?.textContent).toBe('1')
  })

  it('系统优化分析按标题过滤，搜索时自动展开', async () => {
    const container = await renderSidebar()
    await waitFor(() => expect(container.querySelector('.sb-opt-sec .sb-sec-count')?.textContent).toBe('1'))
    expect(optTitles(container)).toEqual([])
    typeSearch(container, '系统优化')
    await waitFor(() => expect(optTitles(container)).toEqual(['系统优化分析']))
    expect(projTitles(container).length).toBe(0)
  })

  it('无任何命中时两个分区各自显示空状态提示，搜索框下方不显示', async () => {
    const container = await renderSidebar()
    typeSearch(container, 'zzz')
    await waitFor(() =>
      expect(Array.from(container.querySelectorAll('.sb-empty')).map((el) => el.textContent)).toEqual([
        '没有匹配的分析',
        '没有匹配的会话',
      ]),
    )
    expect(container.querySelector('.sb-search')?.nextElementSibling?.className).not.toContain('sb-empty')
    expect(projTitles(container).length).toBe(0)
  })

  it('点击清除按钮恢复全部会话并去掉高亮', async () => {
    const container = await renderSidebar()
    typeSearch(container, '登录')
    await waitFor(() => expect(container.querySelectorAll('.sb-hit').length).toBe(1))
    fireEvent.click(container.querySelector('.sb-search-clear') as HTMLElement)
    await waitFor(() => expect(searchInput(container).value).toBe(''))
    await waitFor(() => expect(projTitles(container).sort()).toEqual([...ALL_TITLES].sort()))
    expect(container.querySelectorAll('.sb-hit').length).toBe(0)
    expect(container.querySelector('.sb-search-count')).toBeNull()
  })

  it('按 Esc 清空搜索', async () => {
    const container = await renderSidebar()
    typeSearch(container, '打包')
    await waitFor(() => expect(projTitles(container)).toEqual(['整理打包脚本']))
    fireEvent.keyDown(searchInput(container), { key: 'Escape' })
    await waitFor(() => expect(searchInput(container).value).toBe(''))
    await waitFor(() => expect(projTitles(container).sort()).toEqual([...ALL_TITLES].sort()))
  })

  it('搜索态下新建会话成功后清空搜索，新会话立即可见', async () => {
    const container = await renderSidebar()
    typeSearch(container, '登录')
    await waitFor(() => expect(projTitles(container)).toEqual(['修复登录 Bug']))
    fireEvent.click(container.querySelector('.sb-proj .sb-add') as HTMLElement)
    await waitFor(() => expect(searchInput(container).value).toBe(''))
    await waitFor(() => expect(projTitles(container)).toContain('新建的会话'))
    expect(projTitles(container)).toHaveLength(4)
  })

  it('搜索态下新建项目成功后清空搜索，新项目立即可见', async () => {
    const pickDirectory = vi.fn(() => Promise.resolve('E:\\work\\proj-new'))
    win.electronAPI = { pickDirectory }
    const container = await renderSidebar()
    typeSearch(container, '登录')
    await waitFor(() => expect(projTitles(container)).toEqual(['修复登录 Bug']))
    fireEvent.click(container.querySelector('.sb-newproj-btn') as HTMLElement)
    await waitFor(() => expect(searchInput(container).value).toBe(''))
    await waitFor(() => expect(projNames(container)).toContain('proj-new'))
  })

  it('搜索态下新建系统优化会话成功后清空搜索', async () => {
    sessionStore.set({ activeProjectId: 'p1' })
    const container = await renderSidebar()
    typeSearch(container, '登录')
    await waitFor(() => expect(projTitles(container)).toEqual(['修复登录 Bug']))
    fireEvent.click(container.querySelector('.sb-opt-sec .sb-sec-add') as HTMLElement)
    await waitFor(() => expect(searchInput(container).value).toBe(''))
    await waitFor(() => expect(optTitles(container)).toContain('系统优化'))
  })

  it('取消目录选择时保留搜索词', async () => {
    const pickDirectory = vi.fn(() => Promise.resolve(null))
    win.electronAPI = { pickDirectory }
    const container = await renderSidebar()
    typeSearch(container, '登录')
    await waitFor(() => expect(projTitles(container)).toEqual(['修复登录 Bug']))
    fireEvent.click(container.querySelector('.sb-newproj-btn') as HTMLElement)
    await waitFor(() => expect(pickDirectory).toHaveBeenCalledTimes(1))
    expect(searchInput(container).value).toBe('登录')
    expect(projTitles(container)).toEqual(['修复登录 Bug'])
  })
})
