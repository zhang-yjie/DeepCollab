// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, waitFor } from '@testing-library/react'
import App from '../App'
import { resetBootstrapForTest, sessionStore } from '../store/session'

vi.mock('../api', () => ({
  apiFetch: vi.fn(async (url: string) => {
    const json = (data: unknown) => ({ ok: true, json: async () => data })
    if (url === '/api/config') {
      return json({
        roles: {
          main: { name: '大哥', dot: '大', provider_id: 'deepseek', model: 'deepseek-chat', reasoning_effort: 'medium', api_format: 'openai', reasoning: false },
        },
        providers: [{ id: 'deepseek', name: 'DeepSeek' }],
        permission_mode: 'auto',
        scenes: {},
      })
    }
    if (url === '/api/projects') return json({ projects: [] })
    if (url === '/api/conversations') {
      return json({
        conversations: [
          { id: 'c1', title: '会话一', scenario: 'general', project_id: null, updated_at: '2026-01-01T00:00:00Z', created_at: '2026-01-01T00:00:00Z', model: '', expertise: [], skill: '' },
          { id: 'c2', title: '会话二', scenario: 'general', project_id: null, updated_at: '2026-01-01T00:00:00Z', created_at: '2026-01-01T00:00:00Z', model: '', expertise: [], skill: '' },
        ],
      })
    }
    if (url.includes('/messages')) {
      return json({ conv_id: 'c2', messages: [], mode: 'solo', gate: '', cost_total: 0, active_role: 'main', role_locked: false, plan_list: [] })
    }
    return json({})
  }),
}))

vi.mock('../hooks/ws-manager', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  send: vi.fn(),
  getWsStatus: () => 'open',
  subscribeStatus: () => () => undefined,
  subscribeEvent: () => () => undefined,
}))

beforeAll(() => {
  ;(window as unknown as { electronAPI?: Record<string, unknown> }).electronAPI = {
    winIsMaximized: vi.fn(async () => false),
    onMaximizedChanged: vi.fn(() => () => undefined),
    winMinimize: vi.fn(),
    winMaximizeToggle: vi.fn(),
    winClose: vi.fn(),
    logToFile: vi.fn(),
  }
  Element.prototype.scrollTo = Element.prototype.scrollTo || vi.fn()
})

describe('重启后恢复上次选中的会话', () => {
  beforeEach(() => {
    resetBootstrapForTest()
    sessionStore.set({ activeConvId: '', conversations: [], conversationsLoading: false })
    localStorage.clear()
  })

  afterEach(() => {
    cleanup()
  })

  it('启动引导加载完会话列表后自动切回上次选中的会话', async () => {
    localStorage.setItem('dc-active-conv', 'c2')
    render(<App />)
    await waitFor(() => expect(sessionStore.get().activeConvId).toBe('c2'))
  })

  it('上次选中的会话已不存在时保持未选中，不回退到其他会话', async () => {
    localStorage.setItem('dc-active-conv', 'deleted-conv')
    render(<App />)
    await waitFor(() => expect(sessionStore.get().conversations.length).toBe(2))
    expect(sessionStore.get().activeConvId).toBe('')
  })

  it('activeConvId 变化写入 localStorage，清空时移除键', () => {
    sessionStore.set({ activeConvId: 'c1' })
    expect(localStorage.getItem('dc-active-conv')).toBe('c1')
    sessionStore.set({ activeConvId: '' })
    expect(localStorage.getItem('dc-active-conv')).toBeNull()
  })
})
