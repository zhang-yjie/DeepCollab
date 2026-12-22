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
    main: { provider_id: 'deepseek', model: 'deepseek-v4-flash' },
    expert: { provider_id: 'deepseek', model: 'deepseek-v4-flash' },
  },
  image_gen: {
    enabled: true,
    source: 'custom',
    provider_id: '',
    base_url: 'https://open.bigmodel.cn/api/paas/v4',
    api_key: '****img',
    model: 'glm-image',
    mode: 'sync',
    size: '1280x1280',
    quality: '',
    watermark: null,
    async: { poll_interval_s: 2, timeout_s: 180 },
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

function mockApi(cfg: Record<string, unknown> = CFG) {
  apiFetchMock.mockImplementation(((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url === '/api/config' && init?.method === 'PUT') return Promise.resolve(resp({ ok: true, config: cfg }))
    if (url.startsWith('/api/config')) return Promise.resolve(resp(cfg))
    if (url.startsWith('/api/knowledge/status')) return Promise.resolve(resp({ total: 0 }))
    if (url.startsWith('/api/project-memory')) return Promise.resolve(resp({ path: '', exists: false, content: '', updated_at: null }))
    return Promise.resolve(resp({}))
  }) as typeof apiFetch)
}

beforeEach(() => {
  vi.clearAllMocks()
  mockApi()
  vi.mocked(fetchSkills).mockResolvedValue({ ok: true, skills: [], load_errors: [], state_file_error: '' })
  vi.mocked(reloadSkills).mockResolvedValue({ ok: true })
  vi.mocked(setSkillState).mockResolvedValue({ ok: true })
  vi.mocked(deleteSkill).mockResolvedValue({ ok: true })
  vi.mocked(confirmDialog).mockResolvedValue(true)
})

afterEach(() => {
  cleanup()
})

function tabLabels(): string[] {
  return Array.from(document.querySelectorAll('.settings-tab')).map((el) => (el.textContent ?? '').trim())
}

function sectionTitles(): string[] {
  return Array.from(document.querySelectorAll('.st-section h5')).map((el) => (el.textContent ?? '').trim())
}

async function openSettings() {
  render(<SettingsPanel onClose={() => undefined} />)
  await waitFor(() => expect(document.querySelectorAll('.settings-tab').length).toBeGreaterThan(0))
}

async function openMultimodal() {
  await openSettings()
  fireEvent.click(screen.getByRole('button', { name: '多模态' }))
  return await waitFor(() => {
    const el = document.querySelector('.mm-section')
    expect(el).toBeTruthy()
    return el as HTMLElement
  })
}

function putBody() {
  const call = apiFetchMock.mock.calls.find(
    ([u, init]) => String(u) === '/api/config' && (init as RequestInit | undefined)?.method === 'PUT',
  )
  expect(call).toBeTruthy()
  return JSON.parse(String((call as unknown as [string, RequestInit])[1].body)) as {
    image_gen: { size: string; model: string; source: string }
  }
}

describe('设置-多模态标签', () => {
  it('多模态标签位于技能右侧，数据库页签位于两者之间', async () => {
    await openSettings()
    const labels = tabLabels()
    expect(labels).toContain('多模态')
    expect(labels.indexOf('数据库')).toBe(labels.indexOf('技能') + 1)
    expect(labels.indexOf('多模态')).toBe(labels.indexOf('数据库') + 1)
  })

  it('配置页不再渲染生图模型区块', async () => {
    await openSettings()
    fireEvent.click(screen.getByRole('button', { name: '配置' }))
    await waitFor(() => expect(document.getElementById('role-chinese-think-main')).toBeTruthy())
    expect(sectionTitles().some((t) => t.includes('生图模型'))).toBe(false)
  })

  it('多模态页渲染生图模型与视频/语音占位', async () => {
    await openSettings()
    fireEvent.click(screen.getByRole('button', { name: '多模态' }))
    await waitFor(() => expect(sectionTitles().some((t) => t.includes('生图模型'))).toBe(true))
    const titles = sectionTitles()
    expect(titles.some((t) => t.includes('视频生成'))).toBe(true)
    expect(titles.some((t) => t.includes('语音生成'))).toBe(true)
  })

  it('多模态页修改尺寸后保存写入 image_gen', async () => {
    await openMultimodal()
    const sizeInput = await screen.findByPlaceholderText('1280x1280')
    fireEvent.change(sizeInput, { target: { value: '1568x1056' } })
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[0])
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const body = putBody()
    expect(body.image_gen.size).toBe('1568x1056')
    expect(body.image_gen.model).toBe('glm-image')
    expect(body.image_gen.source).toBe('custom')
  })

  it('生图区块不再提供来源选择，API Key 为密码框且没有显示密钥按钮', async () => {
    const section = await openMultimodal()
    expect(within(section).queryByText('来源')).toBeNull()
    expect(within(section).queryByRole('button', { name: /显示密钥/ })).toBeNull()
    const key = section.querySelector('#mm-image-api-key') as HTMLInputElement
    expect(key.type).toBe('password')
    expect(section.querySelector('#mm-image-provider')).toBeTruthy()
  })

  it('旧配置 source=role_provider 加载后保存写回 custom', async () => {
    mockApi({ ...CFG, image_gen: { ...CFG.image_gen, source: 'role_provider' } })
    await openMultimodal()
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[0])
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    expect(putBody().image_gen.source).toBe('custom')
  })

  it('切到异步出现轮询与超时输入，切回同步隐藏', async () => {
    await openMultimodal()
    const seg = document.querySelector('.mm-seg') as HTMLElement
    fireEvent.click(within(seg).getByRole('button', { name: '异步' }))
    await waitFor(() => expect(document.getElementById('mm-image-poll')).toBeTruthy())
    expect(document.getElementById('mm-image-timeout')).toBeTruthy()
    fireEvent.click(within(seg).getByRole('button', { name: '同步' }))
    await waitFor(() => expect(document.getElementById('mm-image-poll')).toBeNull())
  })

  it('模型字段为纯手动输入，不带下拉候选', async () => {
    const section = await openMultimodal()
    const model = section.querySelector('#mm-image-model') as HTMLInputElement
    expect(model.getAttribute('list')).toBeNull()
    expect(section.querySelector('#image-gen-model-list')).toBeNull()
    expect(section.querySelector('#mm-image-size')?.getAttribute('list')).toBe('image-gen-size-list')
    fireEvent.change(model, { target: { value: 'glm-image-2' } })
    expect(model.value).toBe('glm-image-2')
  })

  it('字段结构与接入页一致：标签在上、输入框显式声明 type 以套用面板样式', async () => {
    const section = await openMultimodal()
    const fields = section.querySelector('.provider-fields') as HTMLElement
    expect(fields).toBeTruthy()
    const rows = Array.from(fields.children).filter((el) => el.classList.contains('st-row'))
    expect(rows.length).toBeGreaterThanOrEqual(4)
    const inputs = Array.from(fields.querySelectorAll('input'))
    expect(inputs.length).toBeGreaterThanOrEqual(4)
    inputs.forEach((el) => expect(el.getAttribute('type')).toBeTruthy())
    expect((section.querySelector('#mm-image-model') as HTMLInputElement).getAttribute('type')).toBe('text')
    expect((section.querySelector('#mm-image-api-key') as HTMLInputElement).getAttribute('type')).toBe('password')
  })
})
