// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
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

const CFG = {
  providers: [
    {
      id: 'deepseek',
      name: 'DeepSeek',
      builtin: true,
      base_url: 'https://api.deepseek.com/v1',
      api_key: '****test',
      api_format: 'chat_completions',
      models: [{ name: 'deepseek-v4-flash', label: 'DeepSeek V4 Flash' }],
    },
  ],
  roles: {
    main: { provider_id: 'deepseek', model: 'deepseek-v4-flash', chinese_think: true },
    expert: { provider_id: 'deepseek', model: 'deepseek-v4-flash', chinese_think: false },
  },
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
    if (url.startsWith('/api/knowledge/status')) return Promise.resolve(resp({ total: 0 }))
    if (url.startsWith('/api/project-memory')) return Promise.resolve(resp({ path: '', exists: false, content: '', updated_at: null }))
    return Promise.resolve(resp({}))
  }) as typeof apiFetch)
  vi.mocked(fetchSkills).mockResolvedValue({ ok: true, skills: [], load_errors: [], state_file_error: '' })
  vi.mocked(reloadSkills).mockResolvedValue({ ok: true })
  vi.mocked(setSkillState).mockResolvedValue({ ok: true })
  vi.mocked(deleteSkill).mockResolvedValue({ ok: true })
  vi.mocked(confirmDialog).mockResolvedValue(true)
})

afterEach(() => {
  cleanup()
})

async function openConfigTab() {
  render(<SettingsPanel onClose={() => undefined} />)
  fireEvent.click(await screen.findByRole('button', { name: '配置' }))
  await waitFor(() => expect(document.getElementById('role-chinese-think-main')).toBeTruthy())
}

function putConfigBody(): Record<string, unknown> {
  const call = apiFetchMock.mock.calls.find(
    ([u, init]) => String(u) === '/api/config' && (init as RequestInit | undefined)?.method === 'PUT',
  )
  expect(call).toBeTruthy()
  return JSON.parse(String((call as unknown as [string, RequestInit])[1].body))
}

describe('设置-配置：角色中文思考开关', () => {
  it('角色卡片渲染中文思考复选框，勾选状态取角色配置', async () => {
    await openConfigTab()
    const mainBox = document.getElementById('role-chinese-think-main') as HTMLInputElement
    const expertBox = document.getElementById('role-chinese-think-expert') as HTMLInputElement
    expect(mainBox.checked).toBe(true)
    expect(expertBox.checked).toBe(false)
    expect(document.querySelectorAll('label[for^="role-chinese-think-"]').length).toBe(2)
  })

  it('勾选专家中文思考后随保存写入 roles', async () => {
    await openConfigTab()
    fireEvent.click(document.getElementById('role-chinese-think-expert') as HTMLInputElement)
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[0])
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const roles = putConfigBody().roles as Record<string, { chinese_think?: boolean }>
    expect(roles.expert.chinese_think).toBe(true)
    expect(roles.main.chinese_think).toBe(true)
  })
})
