// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react'
import { Sidebar } from '../components/Sidebar'
import { DialogHost } from '../components/DialogHost'
import { apiFetch } from '../api'
import { dialogStore } from '../store/dialog'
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

const conv = (id: string, title: string) => ({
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
  project_id: 'p1',
})

const REPORT = {
  id: 'opt-1',
  title: '系统优化分析',
  expertise: ['programming'],
  updated_at: '2026-10-13T10:00:00.000Z',
  created_at: '2026-10-13T10:00:00.000Z',
  project_id: 'p1',
}

let convs = [conv('c1', '修复登录 Bug'), conv('c2', '整理打包脚本')]
let deleteOk = true
let deleteCalls: string[] = []

function mockApi() {
  vi.mocked(apiFetch).mockImplementation(((path: string, init?: RequestInit) => {
    const method = (init?.method ?? 'GET').toUpperCase()
    if (path === '/api/config') return ok({ roles: {}, providers: [], permission_mode: 'ask', scenes: {} })
    if (path === '/api/projects') {
      return ok({ projects: [{ id: 'p1', name: 'proj', workspace: 'w', scene: 'programming' }] })
    }
    if (path === '/api/optimize/reports') return ok({ reports: [REPORT] })
    if (path === '/api/conversations') return ok({ conversations: convs })
    if (method === 'DELETE' && path.startsWith('/api/conversations/')) {
      deleteCalls.push(path)
      return ok({ ok: deleteOk })
    }
    return ok({})
  }) as never)
}

function renderSidebar() {
  const onSwitchConv = vi.fn()
  const utils = render(
    <>
      <Sidebar onSwitchConv={onSwitchConv} />
      <DialogHost />
    </>,
  )
  return { onSwitchConv, container: utils.container }
}

const convRows = (root: HTMLElement) => root.querySelectorAll('.sb-proj .sb-conv')
const firstConvRow = (root: HTMLElement) => root.querySelector('.sb-proj .sb-conv') as HTMLElement
const firstDeleteBtn = (root: HTMLElement) => firstConvRow(root).querySelector('.sb-del') as HTMLElement
const optDeleteBtn = (root: HTMLElement) => root.querySelector('.sb-opt-sec .sb-conv .sb-del') as HTMLElement
const dialogBtn = (cls: string) => document.querySelector(cls) as HTMLElement

beforeEach(() => {
  resetBootstrapForTest()
  convs = [conv('c1', '修复登录 Bug'), conv('c2', '整理打包脚本')]
  deleteOk = true
  deleteCalls = []
  mockApi()
  dialogStore.set({ confirm: null, scenePick: null, toasts: [] })
  sessionStore.set({
    conversations: [],
    projects: [{ id: 'p1', name: 'proj', workspace: 'w', scene: 'programming', created_at: '', updated_at: '' }],
    scenes: {},
    activeConvId: '',
    activeProjectId: 'p1',
    conversationsLoading: false,
    optimizeReportsVersion: 0,
    sidebarCollapsed: false,
  })
})

afterEach(() => {
  cleanup()
  dialogStore.set({ confirm: null, scenePick: null, toasts: [] })
  vi.clearAllMocks()
})

describe('侧栏删除确认', () => {
  it('点会话垃圾桶先弹删除确认，取消后不发删除请求且会话保留', async () => {
    const { container } = renderSidebar()
    await waitFor(() => expect(convRows(container).length).toBe(2))

    fireEvent.click(firstDeleteBtn(container))
    await waitFor(() => expect(dialogStore.get().confirm?.title).toBe('删除会话'))
    const req = dialogStore.get().confirm
    expect(req?.danger).toBe(true)
    expect(req?.message).toContain('修复登录 Bug')
    expect(req?.message).toContain('不可恢复')
    expect(deleteCalls).toEqual([])

    fireEvent.click(dialogBtn('.dialog-actions button'))
    await waitFor(() => expect(dialogStore.get().confirm).toBeNull())
    expect(deleteCalls).toEqual([])
    expect(convRows(container).length).toBe(2)
  })

  it('确认后按会话 id 发 DELETE 并移除该行，被删的是当前会话则切回空会话', async () => {
    sessionStore.set({ activeConvId: 'c1' })
    const { container, onSwitchConv } = renderSidebar()
    await waitFor(() => expect(convRows(container).length).toBe(2))

    fireEvent.click(firstDeleteBtn(container))
    await waitFor(() => expect(dialogStore.get().confirm?.title).toBe('删除会话'))
    fireEvent.click(dialogBtn('.dialog-danger'))

    await waitFor(() => expect(deleteCalls).toEqual(['/api/conversations/c1']))
    await waitFor(() => expect(convRows(container).length).toBe(1))
    expect(onSwitchConv).toHaveBeenCalledWith('')
  })

  it('删除失败时提示错误，当前会话不切换且行保留', async () => {
    deleteOk = false
    sessionStore.set({ activeConvId: 'c1' })
    const { container, onSwitchConv } = renderSidebar()
    await waitFor(() => expect(convRows(container).length).toBe(2))

    fireEvent.click(firstDeleteBtn(container))
    await waitFor(() => expect(dialogStore.get().confirm?.title).toBe('删除会话'))
    fireEvent.click(dialogBtn('.dialog-danger'))

    await waitFor(() => expect(container.querySelector('.toast-error')).toBeTruthy())
    expect(container.querySelector('.toast-error')?.textContent).toContain('删除会话失败')
    expect(onSwitchConv).not.toHaveBeenCalled()
    expect(convRows(container).length).toBe(2)
  })

  it('系统优化分析的删除确认同为危险样式，未确认前不删除', async () => {
    const { container } = renderSidebar()
    await waitFor(() => expect(container.querySelector('.sb-opt-sec .sb-sec-count')?.textContent).toBe('1'))
    fireEvent.click(container.querySelector('.sb-opt-head') as HTMLElement)
    await waitFor(() => expect(container.querySelectorAll('.sb-opt-sec .sb-conv').length).toBe(1))

    fireEvent.click(optDeleteBtn(container))
    await waitFor(() => expect(dialogStore.get().confirm?.title).toBe('删除系统优化分析'))
    expect(dialogStore.get().confirm?.danger).toBe(true)
    expect(document.querySelectorAll('.dialog-danger').length).toBe(1)
    expect(deleteCalls).toEqual([])
  })
})
