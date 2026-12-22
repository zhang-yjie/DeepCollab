// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, waitFor } from '@testing-library/react'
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

const CONV_TITLE = '会话标题'
const CONV_LONG_TITLE = '一个很长很长会被截断的会话标题'
const OPT_TITLE = '系统优化分析'

const conv = {
  id: 'c1',
  title: CONV_TITLE,
  expertise: ['programming'],
  skill: '',
  mode: '',
  permission_mode: 'ask',
  cost_total: 0,
  tokens_total: 0,
  updated_at: '2026-10-13T10:00:00.000Z',
  created_at: '2026-10-13T10:00:00.000Z',
  project_id: 'p1',
}

const optReport = {
  id: 'opt-1',
  title: OPT_TITLE,
  expertise: ['programming'],
  updated_at: '2026-10-13T10:00:00.000Z',
  created_at: '2026-10-13T10:00:00.000Z',
  project_id: 'p1',
}

let convTitle = CONV_TITLE

function mockApi() {
  vi.mocked(apiFetch).mockImplementation(((path: string) => {
    if (path === '/api/config') return ok({ roles: {}, providers: [], permission_mode: 'ask', scenes: {} })
    if (path === '/api/projects') {
      return ok({ projects: [{ id: 'p1', name: 'proj', workspace: 'w', scene: 'programming' }] })
    }
    if (path === '/api/conversations') return ok({ conversations: [{ ...conv, title: convTitle }] })
    if (path === '/api/optimize/reports') return ok({ reports: [optReport] })
    return ok({})
  }) as never)
}

function setMetrics(scroll: number, client: number) {
  Object.defineProperty(HTMLElement.prototype, 'scrollWidth', { configurable: true, get: () => scroll })
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => client })
}

const resizeCallbacks: Array<() => void> = []

class FakeResizeObserver {
  cb: () => void
  constructor(cb: () => void) {
    this.cb = cb
  }
  observe() {
    resizeCallbacks.push(this.cb)
  }
  disconnect() {
    const i = resizeCallbacks.indexOf(this.cb)
    if (i >= 0) resizeCallbacks.splice(i, 1)
  }
}

const flushResize = () => {
  act(() => {
    resizeCallbacks.slice().forEach((cb) => cb())
  })
}

function renderSidebar() {
  const utils = render(<Sidebar onSwitchConv={vi.fn()} />)
  return {
    container: utils.container,
    convTitleEl: async () => {
      await waitFor(() => expect(utils.container.querySelector('.sb-proj-children .sb-conv-title')).not.toBeNull())
      return utils.container.querySelector('.sb-proj-children .sb-conv-title') as HTMLElement
    },
    convRow: () => utils.container.querySelector('.sb-proj-children .sb-conv') as HTMLElement,
    optTitleEl: async () => {
      fireEvent.click(utils.container.querySelector('.sb-opt-head') as HTMLElement)
      await waitFor(() => expect(utils.container.querySelector('.sb-opt-sec .sb-conv-title')).not.toBeNull())
      return utils.container.querySelector('.sb-opt-sec .sb-conv-title') as HTMLElement
    },
  }
}

beforeEach(() => {
  localStorage.clear()
  resetBootstrapForTest()
  convTitle = CONV_TITLE
  resizeCallbacks.length = 0
  vi.stubGlobal('ResizeObserver', FakeResizeObserver)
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
  vi.unstubAllGlobals()
  delete (HTMLElement.prototype as unknown as Record<string, unknown>).scrollWidth
  delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientWidth
})

describe('侧栏会话标题悬浮标签', () => {
  it('标题未截断：会话行与标题都没有 title 属性，悬浮也不出现', async () => {
    setMetrics(60, 160)
    const { convTitleEl, convRow } = renderSidebar()
    const el = await convTitleEl()
    expect(convRow().getAttribute('title')).toBeNull()
    expect(el.getAttribute('title')).toBeNull()
    fireEvent.mouseEnter(el)
    fireEvent.mouseOver(el)
    expect(el.getAttribute('title')).toBeNull()
  })

  it('标题截断：标题元素带上完整标题作为 title', async () => {
    convTitle = CONV_LONG_TITLE
    setMetrics(400, 160)
    const { convTitleEl, convRow } = renderSidebar()
    const el = await convTitleEl()
    expect(convRow().getAttribute('title')).toBeNull()
    await waitFor(() => expect(el.getAttribute('title')).toBe(CONV_LONG_TITLE))
  })

  it('标题由长变短后 title 消失（宽度变化触发重测后不残留）', async () => {
    convTitle = CONV_LONG_TITLE
    setMetrics(400, 160)
    const { container } = renderSidebar()
    await waitFor(() => {
      expect(container.querySelector('.sb-proj-children .sb-conv-title')?.getAttribute('title')).toBe(CONV_LONG_TITLE)
    })
    setMetrics(60, 160)
    flushResize()
    await waitFor(() => {
      expect(container.querySelector('.sb-proj-children .sb-conv-title')?.getAttribute('title')).toBeNull()
    })
  })

  it('系统优化分析行：未截断无 title，截断时才带完整标题', async () => {
    setMetrics(60, 160)
    const short = renderSidebar()
    const shortEl = await short.optTitleEl()
    expect(shortEl.getAttribute('title')).toBeNull()
    cleanup()
    localStorage.clear()
    sessionStore.set({ optimizeOpen: false })

    setMetrics(400, 160)
    const long = renderSidebar()
    const longEl = await long.optTitleEl()
    await waitFor(() => expect(longEl.getAttribute('title')).toBe(OPT_TITLE))
  })
})
