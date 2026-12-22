// v3.xx 回归：切换会话后激活角色需恢复（此前 switchConv 置空 activeRole 后无恢复路径）
// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from '../App'
import { resetBootstrapForTest, sessionStore } from '../store/session'
import { pipelineStore } from '../store/pipeline'

vi.mock('../api', () => ({
  apiFetch: vi.fn(async (url: string) => {
    const json = (data: unknown) => ({ ok: true, json: async () => data })
    if (url === '/api/config') {
      return json({
        roles: {
          main: { name: '大哥', dot: '兄', provider_id: 'deepseek', model: 'deepseek-chat', reasoning_effort: 'medium', api_format: 'openai', reasoning: false },
          expert: { name: '专家', dot: '专', provider_id: 'deepseek', model: 'deepseek-chat', reasoning_effort: 'medium', api_format: 'openai', reasoning: false },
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
      if (url.includes('/c1/')) {
        return json({
          conv_id: 'c1',
          messages: [{ id: 1, role: 'assistant', content: 'hi', msg_type: 'normal', ts: 1 }],
          mode: 'collab',
          gate: '',
          cost_total: 0,
          active_role: 'expert',
          role_locked: true,
          plan_list: [],
        })
      }
      return json({
        conv_id: 'c2',
        messages: [{ id: 2, role: 'assistant', content: 'hi2', msg_type: 'normal', ts: 2 }],
        mode: 'solo',
        gate: '',
        cost_total: 0,
        active_role: 'main',
        role_locked: false,
        plan_list: [],
      })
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

describe('切换会话激活角色恢复（v3.xx 回归）', () => {
  beforeEach(() => {
    resetBootstrapForTest()
    sessionStore.set({ activeConvId: '' })
    pipelineStore.set({ activeRole: null, roleLocked: false, collaborators: [] })
  })

  afterEach(() => {
    cleanup()
  })

  async function openConv(title: string) {
    const item = await screen.findByText(title)
    fireEvent.click(item)
    await waitFor(() => expect(pipelineStore.get().activeRole).not.toBeNull())
  }

  it('首次切换到会话：detail.active_role 恢复激活角色与锁定态', async () => {
    render(<App />)
    await openConv('会话一')
    expect(pipelineStore.get().activeRole).toBe('expert')
    expect(pipelineStore.get().roleLocked).toBe(true)
  })

  it('切回已看过的会话：从 per-conv 缓存恢复激活角色', async () => {
    render(<App />)
    await openConv('会话一')
    act(() => {
      fireEvent.click(screen.getByText('会话二'))
    })
    await waitFor(() => expect(pipelineStore.get().activeRole).toBe('main'))
    act(() => {
      fireEvent.click(screen.getByText('会话一'))
    })
    expect(pipelineStore.get().activeRole).toBe('expert')
    expect(pipelineStore.get().roleLocked).toBe(true)
  })
})
