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

const MAP_PLACEHOLDER = '{"none": {"thinking": {"type": "disabled"}}, "high": {"thinking": {"type": "enabled"}}}'

const CFG = {
  providers: [
    {
      id: 'custom-x',
      name: 'gpt',
      builtin: false,
      base_url: 'https://api.example.com/v1',
      api_key: '****abcd',
      api_format: 'chat_completions',
      models: [
        { name: 'gpt-5.6-sol', label: 'gpt-5.6-sol', context_window: 1000000 },
        {
          name: 'gpt-priced',
          label: 'gpt-priced',
          pricing: { input: 2, output: 4, cached_input: 0.5 },
          reasoning: { key: 'reasoning_effort', options: ['low', 'high'], default: 'high' },
          thinking_map: { none: { thinking: { type: 'disabled' } } },
        },
      ],
    },
  ],
  roles: { main: { provider_id: 'custom-x', model: 'gpt-5.6-sol' } },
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
  await screen.findByText('gpt-5.6-sol')
}

function openModelEditor(modelName: string) {
  fireEvent.click(screen.getByRole('button', { name: `编辑模型 ${modelName}` }))
  return screen.getByRole('dialog', { name: '编辑模型' }) as HTMLElement
}

function putConfigBody(): Record<string, unknown> {
  const call = apiFetchMock.mock.calls.find(
    ([u, init]) => String(u) === '/api/config' && (init as RequestInit | undefined)?.method === 'PUT',
  )
  expect(call).toBeTruthy()
  return JSON.parse(String((call as unknown as [string, RequestInit])[1].body))
}

function modelOf(body: Record<string, unknown>, providerId: string, name: string) {
  const p = (body.providers as Array<{ id: string; models: Array<Record<string, unknown>> }>).find((x) => x.id === providerId)
  return p?.models.find((m) => m.name === name)
}

describe('设置-接入：模型条目编辑（价格 UI 已隐藏，思考档位映射保留）', () => {
  it('编辑弹窗不再展示价格输入，思考映射仍可编辑并随保存写入模型条目', async () => {
    await openAccessTab()
    const dialog = openModelEditor('gpt-5.6-sol')
    expect(screen.queryByPlaceholderText('如 1.00')).toBeNull()
    expect(screen.queryByPlaceholderText('如 2.00')).toBeNull()
    expect(screen.queryByPlaceholderText('如 0.02')).toBeNull()
    expect(screen.queryByText('价格（元/百万 token，可选）')).toBeNull()
    fireEvent.change(screen.getByPlaceholderText(MAP_PLACEHOLDER), {
      target: { value: '{"none": {"thinking": {"type": "disabled"}}, "high": {"thinking": {"type": "enabled"}}}' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '编辑模型' })).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const m = modelOf(putConfigBody(), 'custom-x', 'gpt-5.6-sol')
    expect(m?.thinking_map).toEqual({ none: { thinking: { type: 'disabled' } }, high: { thinking: { type: 'enabled' } } })
    expect(m && 'pricing' in m).toBe(false)
  })

  it('编辑既有带 pricing 的模型并保存后，pricing 原样保留（不删除不改写）', async () => {
    await openAccessTab()
    const dialog = openModelEditor('gpt-priced')
    fireEvent.change(screen.getByPlaceholderText(MAP_PLACEHOLDER), {
      target: { value: '{"high": {"thinking": {"type": "enabled"}}}' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '编辑模型' })).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const m = modelOf(putConfigBody(), 'custom-x', 'gpt-priced')
    expect(m?.pricing).toEqual({ input: 2, output: 4, cached_input: 0.5 })
    expect(m?.thinking_map).toEqual({ high: { thinking: { type: 'enabled' } } })
  })

  it('思考档位映射非法时保存禁用并给出提示', async () => {
    await openAccessTab()
    const dialog = openModelEditor('gpt-5.6-sol')
    const saveBtn = within(dialog).getByRole('button', { name: '保存' }) as HTMLButtonElement
    fireEvent.change(screen.getByPlaceholderText(MAP_PLACEHOLDER), { target: { value: '{oops' } })
    expect(saveBtn.disabled).toBe(true)
    expect(screen.getByText('思考档位映射不是合法 JSON')).toBeTruthy()
    fireEvent.change(screen.getByPlaceholderText(MAP_PLACEHOLDER), { target: { value: '[]' } })
    expect(saveBtn.disabled).toBe(true)
    expect(screen.getByText('思考档位映射需为 JSON 对象（键=档位）')).toBeTruthy()
    fireEvent.change(screen.getByPlaceholderText(MAP_PLACEHOLDER), { target: { value: '{"none": "disabled"}' } })
    expect(saveBtn.disabled).toBe(true)
  })

  it('编辑既有模型时思考映射按原值回填，且弹窗内无价格输入', async () => {
    await openAccessTab()
    openModelEditor('gpt-priced')
    expect((screen.getByPlaceholderText(MAP_PLACEHOLDER) as HTMLTextAreaElement).value).toBe(
      '{"none":{"thinking":{"type":"disabled"}}}',
    )
    expect(screen.queryByPlaceholderText('如 1.00')).toBeNull()
  })

  it('清空思考映射后保存，thinking_map 不再保留；已有 pricing 不受影响', async () => {
    await openAccessTab()
    const dialog = openModelEditor('gpt-priced')
    fireEvent.change(screen.getByPlaceholderText(MAP_PLACEHOLDER), { target: { value: '' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '编辑模型' })).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const m = modelOf(putConfigBody(), 'custom-x', 'gpt-priced')
    expect(m && 'thinking_map' in m).toBe(false)
    expect(m?.pricing).toEqual({ input: 2, output: 4, cached_input: 0.5 })
  })

  it('清空推理档位入参三项后保存，reasoning 不再保留；thinking_map 与 pricing 不受影响', async () => {
    await openAccessTab()
    const dialog = openModelEditor('gpt-priced')
    expect((screen.getByPlaceholderText('如 thinking_level / reasoning_effort') as HTMLInputElement).value).toBe('reasoning_effort')
    fireEvent.change(screen.getByPlaceholderText('如 thinking_level / reasoning_effort'), { target: { value: '' } })
    fireEvent.change(screen.getByPlaceholderText('英文逗号隔开，如 low,high,max'), { target: { value: '' } })
    fireEvent.change(screen.getByPlaceholderText('如 high'), { target: { value: '' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '编辑模型' })).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const m = modelOf(putConfigBody(), 'custom-x', 'gpt-priced')
    expect(m && 'reasoning' in m).toBe(false)
    expect(m?.thinking_map).toEqual({ none: { thinking: { type: 'disabled' } } })
    expect(m?.pricing).toEqual({ input: 2, output: 4, cached_input: 0.5 })
  })

  it('清空最大上下文长度后保存，context_window 不再保留', async () => {
    await openAccessTab()
    const dialog = openModelEditor('gpt-5.6-sol')
    expect((screen.getByPlaceholderText('如 128000') as HTMLInputElement).value).toBe('1000000')
    fireEvent.change(screen.getByPlaceholderText('如 128000'), { target: { value: '' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '编辑模型' })).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const m = modelOf(putConfigBody(), 'custom-x', 'gpt-5.6-sol')
    expect(m && 'context_window' in m).toBe(false)
  })
})
