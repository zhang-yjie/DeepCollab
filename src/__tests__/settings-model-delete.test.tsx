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

const ZHIPU_MODELS = [
  { name: 'glm-5.3-flash', label: 'GLM 5.3 Flash', capabilities: { vision: true, image_gen: false, tool_calling: true } },
  { name: 'glm-5.2', label: 'GLM 5.2', capabilities: { vision: true, image_gen: false, tool_calling: true } },
  { name: 'glm-image', label: 'GLM Image（生图）', capabilities: { vision: false, image_gen: true, tool_calling: false } },
]

const CFG = {
  providers: [
    {
      id: 'zhipu',
      name: '智谱 BigModel',
      builtin: true,
      base_url: 'https://open.bigmodel.cn/api/paas/v4',
      api_key: '****abcd',
      api_format: 'chat_completions',
      models: ZHIPU_MODELS.map((m) => ({ ...m, capabilities: { ...m.capabilities } })),
    },
  ],
  roles: { main: { provider_id: 'zhipu', model: 'glm-5.2' } },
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
    if (url.startsWith('/api/providers/sync-models')) return Promise.resolve(resp({ ok: true, models: ZHIPU_MODELS.map((m) => ({ ...m, capabilities: { ...m.capabilities } })) }))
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
  await screen.findByText('glm-5.3-flash')
}

function putConfigBody(): Record<string, unknown> {
  const call = apiFetchMock.mock.calls.find(
    ([u, init]) => String(u) === '/api/config' && (init as RequestInit | undefined)?.method === 'PUT',
  )
  expect(call).toBeTruthy()
  return JSON.parse(String((call as unknown as [string, RequestInit])[1].body))
}

describe('设置-接入：内置供应商模型删除', () => {
  it('内置供应商每个模型条目显示叉号删除按钮', async () => {
    await openAccessTab()
    const rows = document.querySelectorAll('.provider-model-row')
    expect(rows.length).toBe(3)
    for (const row of rows) {
      expect(within(row as HTMLElement).getByTitle('删除模型（可再次同步恢复）')).toBeTruthy()
    }
    expect(screen.queryByTitle('编辑模型')).toBeNull()
  })

  it('点击叉号删除模型并随保存写入配置，绑定该模型的角色回落首个剩余模型', async () => {
    await openAccessTab()
    const row = screen.getByText('glm-5.2').closest('.provider-model-row') as HTMLElement
    fireEvent.click(within(row).getByTitle('删除模型（可再次同步恢复）'))
    expect(screen.queryByText('glm-5.2')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const body = putConfigBody()
    const zhipu = (body.providers as Array<{ id: string; models: Array<{ name: string }> }>).find((p) => p.id === 'zhipu')
    expect(zhipu?.models.map((m) => m.name)).toEqual(['glm-5.3-flash', 'glm-image'])
    expect((body.roles as Record<string, { model: string }>).main.model).toBe('glm-5.3-flash')
  })

  it('删除后点同步模型可重新全量拉取模型列表', async () => {
    await openAccessTab()
    const row = screen.getByText('glm-5.2').closest('.provider-model-row') as HTMLElement
    fireEvent.click(within(row).getByTitle('删除模型（可再次同步恢复）'))
    expect(screen.queryByText('glm-5.2')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '同步模型' }))
    await waitFor(() => expect(screen.getByText('glm-5.2')).toBeTruthy())
    expect(document.querySelectorAll('.provider-model-row').length).toBe(3)
    const syncCall = apiFetchMock.mock.calls.find(([u]) => String(u) === '/api/providers/sync-models')
    expect(syncCall).toBeTruthy()
  })

  it('保存配置时模型条目不再写入 vision 标注（多模态只看角色开关）', async () => {
    await openAccessTab()
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const body = putConfigBody()
    const zhipu = (body.providers as Array<{
      id: string
      models: Array<{ name: string; capabilities?: Record<string, boolean> }>
    }>).find((p) => p.id === 'zhipu')
    expect(zhipu?.models.length).toBe(3)
    for (const m of zhipu?.models ?? []) {
      expect('vision' in (m.capabilities ?? {})).toBe(false)
    }
  })
})
