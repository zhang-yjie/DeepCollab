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

const conv = (id: string, title: string, projectId: string, starred = false) => ({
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
  starred,
})

const CONVS = [
  conv('c1', '修复登录 Bug', 'p1', true),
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
  starred: false,
}

const PROJECTS = [
  { id: 'p1', name: 'proj-a', workspace: 'wa', scene: 'programming' },
  { id: 'p2', name: 'proj-b', workspace: 'wb', scene: 'programming' },
]

const starCalls: Array<{ path: string; method: string; body: unknown }> = []

function mockApi() {
  vi.mocked(apiFetch).mockImplementation(((path: string, init?: RequestInit) => {
    const method = (init?.method ?? 'GET').toUpperCase()
    if (path === '/api/config') return ok({ roles: {}, providers: [], permission_mode: 'ask', scenes: {} })
    if (path === '/api/projects') return ok({ projects: PROJECTS })
    if (path === '/api/conversations') return ok({ conversations: CONVS })
    if (path === '/api/optimize/reports') return ok({ reports: [REPORT] })
    if (method === 'PUT' && path.endsWith('/starred')) {
      starCalls.push({ path, method, body: JSON.parse(String(init?.body ?? '{}')) })
      return ok({ ok: true })
    }
    return ok({})
  }) as never)
}

async function renderSidebar() {
  const onSwitchConv = vi.fn()
  const utils = render(<Sidebar onSwitchConv={onSwitchConv} />)
  await waitFor(() => expect(utils.container.querySelectorAll('.sb-proj .sb-conv').length).toBe(3))
  return { container: utils.container, onSwitchConv }
}

const projTitles = (root: HTMLElement) =>
  Array.from(root.querySelectorAll('.sb-proj .sb-conv-title')).map((el) => el.textContent)
const optTitles = (root: HTMLElement) =>
  Array.from(root.querySelectorAll('.sb-opt-sec .sb-conv-title')).map((el) => el.textContent)
const convStars = (root: HTMLElement) =>
  Array.from(root.querySelectorAll('.sb-proj .sb-conv .sb-star')) as HTMLElement[]
const searchStar = (root: HTMLElement) => root.querySelector('.sb-search-star') as HTMLElement

beforeEach(() => {
  localStorage.clear()
  resetBootstrapForTest()
  starCalls.length = 0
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
})

describe('侧栏会话收藏星标', () => {
  it('会话标题后的星标显示收藏状态，点击后调 starred 接口并变黄', async () => {
    const { container, onSwitchConv } = await renderSidebar()
    const stars = convStars(container)
    expect(stars.length).toBe(3)
    expect(stars[0].className).toContain('on')
    expect(stars[1].className).not.toContain('on')

    fireEvent.click(stars[1])
    await waitFor(() => expect(starCalls.length).toBe(1))
    expect(starCalls[0]).toEqual({
      path: '/api/conversations/c2/starred',
      method: 'PUT',
      body: { starred: true },
    })
    await waitFor(() => expect(convStars(container)[1].className).toContain('on'))
    expect(convStars(container)[0].className).toContain('on')
    expect(onSwitchConv).not.toHaveBeenCalled()
  })

  it('再点已收藏的星标取消收藏', async () => {
    const { container } = await renderSidebar()
    fireEvent.click(convStars(container)[0])
    await waitFor(() => expect(starCalls.length).toBe(1))
    expect(starCalls[0].body).toEqual({ starred: false })
    await waitFor(() => expect(convStars(container)[0].className).not.toContain('on'))
  })

  it('搜索框后的收藏按钮点亮后只显示收藏会话，再点恢复全部', async () => {
    const { container } = await renderSidebar()
    const btn = searchStar(container)
    expect(btn.className).not.toContain('on')

    fireEvent.click(btn)
    await waitFor(() => expect(btn.className).toContain('on'))
    await waitFor(() => expect(projTitles(container)).toEqual(['修复登录 Bug']))
    expect(container.querySelector('.sb-search-count')?.textContent).toBe('1/4')

    fireEvent.click(btn)
    await waitFor(() => expect(btn.className).not.toContain('on'))
    await waitFor(() => expect(projTitles(container).sort()).toEqual([...ALL_TITLES].sort()))
    expect(container.querySelector('.sb-search-count')).toBeNull()
  })

  it('搜索词与收藏过滤组合：未收藏的命中会话被过滤掉', async () => {
    const { container } = await renderSidebar()
    fireEvent.click(searchStar(container))
    await waitFor(() => expect(projTitles(container)).toEqual(['修复登录 Bug']))

    const input = container.querySelector('.sb-search-input') as HTMLInputElement
    fireEvent.change(input, { target: { value: '整理' } })
    await waitFor(() => expect(projTitles(container)).toEqual([]))

    fireEvent.change(input, { target: { value: '修复' } })
    await waitFor(() => expect(projTitles(container)).toEqual(['修复登录 Bug']))
  })

  it('系统优化报告行支持收藏，开启收藏过滤时只显示收藏的报告', async () => {
    const { container } = await renderSidebar()
    fireEvent.click(container.querySelector('.sb-opt-head') as HTMLElement)
    await waitFor(() => expect(container.querySelectorAll('.sb-opt-sec .sb-conv').length).toBe(1))

    const reportStar = container.querySelector('.sb-opt-sec .sb-conv .sb-star') as HTMLElement
    expect(reportStar.className).not.toContain('on')
    fireEvent.click(reportStar)
    await waitFor(() => expect(starCalls.length).toBe(1))
    expect(starCalls[0].path).toBe('/api/conversations/opt-1/starred')
    await waitFor(() =>
      expect((container.querySelector('.sb-opt-sec .sb-conv .sb-star') as HTMLElement).className).toContain('on'),
    )

    fireEvent.click(searchStar(container))
    await waitFor(() => expect(optTitles(container)).toEqual(['系统优化分析']))
    expect(projTitles(container)).toEqual(['修复登录 Bug'])
  })
})
