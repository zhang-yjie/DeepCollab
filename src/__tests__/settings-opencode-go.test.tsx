// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { SettingsPanel } from '../components/SettingsPanel'
import { apiFetch, deleteSkill, fetchSkills, reloadSkills, setSkillState } from '../api'
import { confirmDialog } from '../store/dialog'

vi.mock('../api', () => ({
  apiFetch: vi.fn(),
  fetchSkills: vi.fn(),
  reloadSkills: vi.fn(),
  setSkillState: vi.fn(),
  deleteSkill: vi.fn(),
}))
vi.mock('../store/dialog', () => ({
  confirmDialog: vi.fn(() => Promise.resolve(true)),
  toast: vi.fn(),
}))

const apiFetchMock = vi.mocked(apiFetch)
const fetchSkillsMock = vi.mocked(fetchSkills)

const GO_MODELS = [
  { name: 'deepseek-v4-flash', label: 'DeepSeek V4 Flash', capabilities: { vision: false, image_gen: false, tool_calling: true } },
  { name: 'glm-5.2', label: 'GLM 5.2', capabilities: { vision: true, image_gen: false, tool_calling: true } },
]

const CFG = {
  providers: [
    {
      id: 'deepseek',
      name: 'DeepSeek',
      builtin: true,
      base_url: 'https://api.deepseek.com/v1',
      api_key: '****ds01',
      api_format: 'chat_completions',
      models: [{ name: 'deepseek-v4-flash', label: 'DeepSeek V4 Flash', capabilities: { vision: false, image_gen: false, tool_calling: true } }],
    },
    {
      id: 'opencode-go',
      name: 'OpenCode Go',
      builtin: true,
      base_url: 'https://opencode.ai/zen/go/v1',
      api_key: '****go01',
      api_format: 'chat_completions',
      models: GO_MODELS.map((m) => ({ ...m, capabilities: { ...m.capabilities } })),
    },
  ],
  roles: { main: { provider_id: 'deepseek', model: 'deepseek-v4-flash' } },
  scenes: {},
  trace_enabled: false,
  preferences: {},
  llm: {},
  guards: {},
  permission_mode: 'ask',
}

function resp(data: unknown) {
  return { ok: true, json: async () => data } as Response
}

beforeEach(() => {
  vi.clearAllMocks()
  apiFetchMock.mockImplementation(((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/api/config' && init?.method === 'PUT') return Promise.resolve(resp({ ok: true, config: CFG }))
    if (url.startsWith('/api/config')) return Promise.resolve(resp(CFG))
    if (url.startsWith('/api/providers/sync-models')) return Promise.resolve(resp({ ok: true, models: GO_MODELS }))
    if (url.startsWith('/api/knowledge/status')) return Promise.resolve(resp({ total: 0 }))
    if (url.startsWith('/api/project-memory')) return Promise.resolve(resp({ path: '', exists: false, content: '', updated_at: null }))
    return Promise.resolve(resp({}))
  }) as typeof apiFetch)
  fetchSkillsMock.mockResolvedValue({ ok: true, skills: [], load_errors: [], state_file_error: '' })
  vi.mocked(reloadSkills).mockResolvedValue({ ok: true })
  vi.mocked(setSkillState).mockResolvedValue({ ok: true })
  vi.mocked(deleteSkill).mockResolvedValue({ ok: true })
  vi.mocked(confirmDialog).mockResolvedValue(true)
})

afterEach(() => {
  cleanup()
})

async function openAccessTab() {
  render(<SettingsPanel onClose={() => undefined} />)
  fireEvent.click(await screen.findByRole('button', { name: '接入' }))
  return (await screen.findByDisplayValue('OpenCode')).closest('.provider-card') as HTMLElement
}

describe('设置-接入：仅有 opencode-go 时的渲染', () => {
  it('渲染 OpenCode 卡片与 API Key 输入框，不渲染免费套餐区块', async () => {
    const card = await openAccessTab()
    expect(card).toBeTruthy()
    expect(within(card).getByText('付费套餐')).toBeTruthy()
    expect(within(card).queryByText('免费套餐')).toBeNull()
    expect(within(card).getByText('API Key')).toBeTruthy()
    const keyInput = card.querySelector('input[type="password"]') as HTMLInputElement
    expect(keyInput).toBeTruthy()
    expect(keyInput.value).toBe('****go01')
    expect(within(card).getByText('deepseek-v4-flash')).toBeTruthy()
    expect(within(card).getByText('glm-5.2')).toBeTruthy()
    expect(within(card).getByRole('button', { name: '测试连接' })).toBeTruthy()
    expect(document.querySelectorAll('.provider-card').length).toBe(2)
  })

  it('同步模型按 opencode-go 端点请求且不按免费套餐过滤', async () => {
    const card = await openAccessTab()
    fireEvent.click(within(card).getByRole('button', { name: '同步模型' }))
    await waitFor(() =>
      expect(apiFetchMock.mock.calls.some(([u]) => String(u) === '/api/providers/sync-models')).toBe(true),
    )
    const call = apiFetchMock.mock.calls.find(
      ([u]) => String(u) === '/api/providers/sync-models',
    ) as unknown as [string, RequestInit]
    const body = JSON.parse(String(call[1].body))
    expect(body.provider_id).toBe('opencode-go')
    expect(body.base_url).toBe('https://opencode.ai/zen/go/v1')
    expect(body.free_only).toBe(false)
  })
})
