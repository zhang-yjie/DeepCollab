// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { FlowPanel } from '../components/FlowPanel'
import { sessionStore } from '../store/session'
import { pipelineStore } from '../store/pipeline'
import { messagesStore } from '../store/messages'
import { subtasksStore } from '../store/subtasks'
import { collabStore } from '../store/collab'
import { apiFetch } from '../api'

vi.mock('../api', () => ({ apiFetch: vi.fn() }))
vi.mock('../hooks/ws-manager', () => ({ send: vi.fn(), subscribeEvent: vi.fn(() => () => {}) }))
vi.mock('../store/dialog', () => ({
  confirmDialog: vi.fn(() => Promise.resolve(true)),
  toast: vi.fn(),
}))

const apiFetchMock = vi.mocked(apiFetch)

function okJson(payload: Record<string, unknown>) {
  return { ok: true, json: async () => payload } as Response
}

function topTabs() {
  return Array.from(document.querySelectorAll('.fp-tabs > button')).map((b) =>
    (b.textContent ?? '').trim()
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  apiFetchMock.mockResolvedValue(
    okJson({ ok: true, active: false, confirmed: [], pending: [], items: [] })
  )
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
  collabStore.set({})
})

afterEach(() => {
  cleanup()
})

describe('FlowPanel 顶层页签（明细已隐藏）', () => {
  it('顶层页签顺序为 活动/咨询/事实/工作流 且无「明细」，点击切换 flowTab、咨询渲染为面板而非抽屉', async () => {
    render(<FlowPanel />)
    expect(topTabs()).toEqual(['活动', '咨询', '事实', '工作流'])
    expect(screen.queryByRole('button', { name: '明细' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '咨询' }))
    expect(sessionStore.get().flowTab).toBe('side')
    expect(document.querySelector('.fp-side')).toBeTruthy()
    expect(document.querySelector('.drawer-backdrop')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '事实' }))
    expect(sessionStore.get().flowTab).toBe('facts')
    await waitFor(() => expect(apiFetchMock).toHaveBeenCalled())
    fireEvent.click(screen.getByRole('button', { name: '工作流' }))
    expect(sessionStore.get().flowTab).toBe('collab')
    fireEvent.click(screen.getByRole('button', { name: '活动' }))
    expect(sessionStore.get().flowTab).toBe('prop')
  })

  it('持久化的 flowTab 为 reconcile 时回落活动页：渲染角色板块且不挂载明细面板', () => {
    sessionStore.set({ flowTab: 'reconcile' })
    const { container } = render(<FlowPanel />)
    expect(topTabs()).toEqual(['活动', '咨询', '事实', '工作流'])
    expect(container.querySelector('.role-title-row')).toBeTruthy()
    expect(container.querySelector('.fp-tab.active')?.textContent?.trim()).toBe('活动')
  })
})
