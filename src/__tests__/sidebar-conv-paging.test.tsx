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

const BIG = Array.from({ length: 45 }, (_, i) => conv(`c${i}`, `会话 ${String(i + 1).padStart(2, '0')}`, 'p1'))
const SMALL = [conv('s1', '小项目一', 'p2'), conv('s2', '小项目二', 'p2')]

const PROJECTS = [
  { id: 'p1', name: 'proj-big', workspace: 'w1', scene: 'programming' },
  { id: 'p2', name: 'proj-small', workspace: 'w2', scene: 'programming' },
]

function mockApi() {
  vi.mocked(apiFetch).mockImplementation(((path: string) => {
    if (path === '/api/config') return ok({ roles: {}, providers: [], permission_mode: 'ask', scenes: {} })
    if (path === '/api/projects') return ok({ projects: PROJECTS })
    if (path === '/api/conversations') return ok({ conversations: [...BIG, ...SMALL] })
    if (path === '/api/optimize/reports') return ok({ reports: [] })
    return ok({})
  }) as never)
}

const projTitles = (root: HTMLElement) =>
  Array.from(root.querySelectorAll('.sb-proj .sb-conv-title')).map((el) => el.textContent)
const moreBtn = (root: HTMLElement) => root.querySelectorAll('.sb-more')[0] as
  | HTMLButtonElement
  | undefined
const projCount = (root: HTMLElement, index = 0) =>
  root.querySelectorAll('.sb-proj-count')[index]?.textContent

async function renderSidebar() {
  const utils = render(<Sidebar onSwitchConv={vi.fn()} />)
  await waitFor(() => expect(utils.container.querySelectorAll('.sb-proj .sb-conv').length).toBeGreaterThan(0))
  return utils.container
}

beforeEach(() => {
  resetBootstrapForTest()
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
  })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('侧栏会话列表分段渲染', () => {
  it('超过 20 条的会话只渲染前 20 条，底部显示剩余条数', async () => {
    const container = await renderSidebar()
    const titles = projTitles(container)
    expect(titles).toHaveLength(22)
    expect(titles.slice(0, 20)).toEqual(BIG.slice(0, 20).map((c) => c.title))
    expect(titles.slice(20)).toEqual(['小项目一', '小项目二'])
    expect(moreBtn(container)?.textContent).toBe('显示更多（还有 25 条）')
  })

  it('项目计数徽标显示会话总数而非已渲染条数', async () => {
    const container = await renderSidebar()
    expect(projCount(container, 0)).toBe('45')
    expect(projCount(container, 1)).toBe('2')
  })

  it('点击显示更多每次追加 20 条，全部展开后按钮消失', async () => {
    const container = await renderSidebar()
    fireEvent.click(moreBtn(container) as HTMLButtonElement)
    await waitFor(() => expect(projTitles(container)).toHaveLength(42))
    expect(projTitles(container).slice(20, 40)).toEqual(BIG.slice(20, 40).map((c) => c.title))
    expect(moreBtn(container)?.textContent).toBe('显示更多（还有 5 条）')
    fireEvent.click(moreBtn(container) as HTMLButtonElement)
    await waitFor(() => expect(projTitles(container)).toHaveLength(47))
    expect(moreBtn(container)).toBeUndefined()
  })

  it('20 条以内的项目不显示显示更多按钮', async () => {
    const container = await renderSidebar()
    expect(container.querySelectorAll('.sb-more')).toHaveLength(1)
    expect(projCount(container, 1)).toBe('2')
  })

  it('搜索命中超过 20 条时同样分段展示，命中文案按剩余条数给出', async () => {
    const container = await renderSidebar()
    const input = container.querySelector('.sb-search-input') as HTMLInputElement
    fireEvent.change(input, { target: { value: '会话' } })
    await waitFor(() => expect(projTitles(container)).toHaveLength(20))
    expect(moreBtn(container)?.textContent).toBe('显示更多（还有 25 条）')
    expect(container.querySelector('.sb-search-count')?.textContent).toBe('45/47')
  })
})
