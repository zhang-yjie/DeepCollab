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
      id: 'zhipu',
      name: '智谱',
      builtin: true,
      base_url: 'https://open.bigmodel.cn/api/paas/v4',
      api_key: '****test',
      api_format: 'chat_completions',
      models: [{ name: 'glm-5.2', label: 'GLM 5.2' }],
    },
  ],
  roles: {
    main: { provider_id: 'zhipu', model: 'glm-5.2' },
    expert: { provider_id: 'zhipu', model: 'glm-5.2' },
  },
  image_gen: {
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
  video_gen: {
    provider_id: '',
    base_url: 'https://open.bigmodel.cn/api/paas/v4',
    api_key: '****vid',
    model: 'cogvideox-3',
    size: '1280x720',
    duration: 5,
    fps: 30,
    with_audio: false,
    quality: '',
    async: { poll_interval_s: 5, timeout_s: 600 },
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
    if (url.startsWith('/api/video-gen/test')) return Promise.resolve(resp({ ok: true, task_id: 'task-xyz' }))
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

async function openMultimodal() {
  render(<SettingsPanel onClose={() => undefined} />)
  await waitFor(() => expect(document.querySelectorAll('.settings-tab').length).toBeGreaterThan(0))
  fireEvent.click(screen.getByRole('button', { name: '多模态' }))
  await waitFor(() => expect(document.getElementById('mm-video-model')).toBeTruthy())
}

function putBody() {
  const call = apiFetchMock.mock.calls.find(
    ([u, init]) => String(u) === '/api/config' && (init as RequestInit | undefined)?.method === 'PUT',
  )
  expect(call).toBeTruthy()
  return JSON.parse(String((call as unknown as [string, RequestInit])[1].body)) as {
    video_gen: { model: string; size: string; duration: number; fps: number; with_audio: boolean; provider_id: string }
  }
}

function putRaw() {
  const call = apiFetchMock.mock.calls.find(
    ([u, init]) => String(u) === '/api/config' && (init as RequestInit | undefined)?.method === 'PUT',
  )
  expect(call).toBeTruthy()
  return JSON.parse(String((call as unknown as [string, RequestInit])[1].body)) as {
    video_gen: Record<string, unknown>
  }
}

describe('设置-多模态：视频生成', () => {
  it('渲染视频生成区块与全部字段', async () => {
    await openMultimodal()
    const titles = Array.from(document.querySelectorAll('.st-section h5')).map((el) => (el.textContent ?? '').trim())
    expect(titles.some((t) => t.startsWith('视频生成'))).toBe(true)
    for (const id of ['mm-video-provider', 'mm-video-base-url', 'mm-video-api-key', 'mm-video-model',
      'mm-video-size', 'mm-video-duration', 'mm-video-fps', 'mm-video-quality', 'mm-video-audio',
      'mm-video-poll', 'mm-video-timeout']) {
      expect(document.getElementById(id), id).toBeTruthy()
    }
    expect((document.getElementById('mm-video-model') as HTMLInputElement).value).toBe('cogvideox-3')
    expect((document.getElementById('mm-video-size') as HTMLInputElement).value).toBe('1280x720')
  })

  it('所有输入框带显式 type，API Key 为密码框且无显示密钥按钮', async () => {
    await openMultimodal()
    for (const el of Array.from(document.querySelectorAll('.mm-section'))[1].querySelectorAll('input')) {
      expect(el.getAttribute('type'), el.id).toBeTruthy()
    }
    expect((document.getElementById('mm-video-api-key') as HTMLInputElement).type).toBe('password')
    const texts = Array.from(document.querySelectorAll('button')).map((b) => (b.textContent ?? '').trim())
    expect(texts).not.toContain('显示密钥')
    expect(texts).not.toContain('隐藏密钥')
  })

  it('修改视频模型与分辨率后保存写入 video_gen', async () => {
    await openMultimodal()
    fireEvent.change(document.getElementById('mm-video-model') as HTMLInputElement, { target: { value: 'cogvideox-2' } })
    fireEvent.change(document.getElementById('mm-video-size') as HTMLInputElement, { target: { value: '1920x1080' } })
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[0])
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const vg = putBody().video_gen
    expect(vg.model).toBe('cogvideox-2')
    expect(vg.size).toBe('1920x1080')
  })

  it('时长/帧率/音效改动随保存提交为数字与布尔', async () => {
    await openMultimodal()
    fireEvent.change(document.getElementById('mm-video-duration') as HTMLSelectElement, { target: { value: '10' } })
    fireEvent.change(document.getElementById('mm-video-fps') as HTMLSelectElement, { target: { value: '60' } })
    fireEvent.change(document.getElementById('mm-video-audio') as HTMLSelectElement, { target: { value: 'on' } })
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[0])
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const vg = putBody().video_gen
    expect(vg.duration).toBe(10)
    expect(vg.fps).toBe(60)
    expect(vg.with_audio).toBe(true)
  })

  it('测试连接把当前表单值提交到 video-gen 端点并展示任务 id', async () => {
    await openMultimodal()
    fireEvent.change(document.getElementById('mm-video-model') as HTMLInputElement, { target: { value: 'cogvideox-2' } })
    const videoSection = Array.from(document.querySelectorAll('.mm-section'))[1] as HTMLElement
    fireEvent.click(within(videoSection).getByRole('button', { name: '测试连接' }))
    await waitFor(() => expect(screen.getByText(/任务已提交：task-xyz/)).toBeTruthy())
    const call = apiFetchMock.mock.calls.find(([u]) => String(u) === '/api/video-gen/test')
    expect(call).toBeTruthy()
    const body = JSON.parse(String((call as unknown as [string, RequestInit])[1].body)) as Record<string, unknown>
    expect(body.model).toBe('cogvideox-2')
    expect(body.duration).toBe(5)
    expect(body.fps).toBe(30)
  })

  it('协议下拉提供智谱/火山方舟/可灵三个选项，默认智谱', async () => {
    await openMultimodal()
    const sel = document.getElementById('mm-video-protocol') as HTMLSelectElement
    expect(sel).toBeTruthy()
    expect(Array.from(sel.querySelectorAll('option')).map((o) => o.value)).toEqual(['zhipu', 'ark', 'kling'])
    expect(sel.value).toBe('zhipu')
  })

  it('切到可灵：只显示 API Key，隐藏供应商、帧率与画质，保留音效', async () => {
    await openMultimodal()
    fireEvent.change(document.getElementById('mm-video-protocol') as HTMLSelectElement, { target: { value: 'kling' } })
    await waitFor(() => expect((document.getElementById('mm-video-model') as HTMLInputElement).value).toBe('kling-2.6'))
    expect(document.getElementById('mm-video-ak')).toBeNull()
    expect(document.getElementById('mm-video-sk')).toBeNull()
    expect(document.getElementById('mm-video-provider')).toBeNull()
    expect(document.getElementById('mm-video-fps')).toBeNull()
    expect(document.getElementById('mm-video-quality')).toBeNull()
    expect(document.getElementById('mm-video-audio')).toBeTruthy()
    expect((document.getElementById('mm-video-base-url') as HTMLInputElement).value).toBe('https://api-beijing.klingai.com')
    const key = document.getElementById('mm-video-api-key') as HTMLInputElement
    expect(key.type).toBe('password')
    expect(key.placeholder).toBe('可灵控制台 API Key')
  })

  it('可灵保存写入 protocol 与 API Key 字段', async () => {
    await openMultimodal()
    fireEvent.change(document.getElementById('mm-video-protocol') as HTMLSelectElement, { target: { value: 'kling' } })
    await waitFor(() => expect((document.getElementById('mm-video-model') as HTMLInputElement).value).toBe('kling-2.6'))
    fireEvent.change(document.getElementById('mm-video-api-key') as HTMLInputElement, { target: { value: 'kling-key-999' } })
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[0])
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const vg = putRaw().video_gen
    expect(vg.protocol).toBe('kling')
    expect(vg.api_key).toBe('kling-key-999')
    expect(vg.base_url).toBe('https://api-beijing.klingai.com')
    expect(vg.model).toBe('kling-2.6')
  })

  it('切到火山方舟：带出方舟地址与模型，无帧率/画质但有音效', async () => {
    await openMultimodal()
    fireEvent.change(document.getElementById('mm-video-protocol') as HTMLSelectElement, { target: { value: 'ark' } })
    await waitFor(() => expect((document.getElementById('mm-video-base-url') as HTMLInputElement).value)
      .toBe('https://ark.cn-beijing.volces.com/api/v3'))
    expect((document.getElementById('mm-video-model') as HTMLInputElement).value)
      .toBe('doubao-seedance-1-0-pro-250528')
    expect(document.getElementById('mm-video-fps')).toBeNull()
    expect(document.getElementById('mm-video-quality')).toBeNull()
    expect(document.getElementById('mm-video-audio')).toBeTruthy()
    expect(document.getElementById('mm-video-api-key')).toBeTruthy()
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[0])
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    const vg = putRaw().video_gen
    expect(vg.protocol).toBe('ark')
    expect(vg.base_url).toBe('https://ark.cn-beijing.volces.com/api/v3')
  })

  it('可灵时长按模型放开：2.6 为 5/10，4.5-preview 为 3~45 且 3 秒可保存', async () => {
    await openMultimodal()
    fireEvent.change(document.getElementById('mm-video-protocol') as HTMLSelectElement, { target: { value: 'kling' } })
    await waitFor(() => expect((document.getElementById('mm-video-model') as HTMLInputElement).value).toBe('kling-2.6'))
    let dur = document.getElementById('mm-video-duration') as HTMLInputElement
    expect(dur.type).toBe('number')
    expect(dur.min).toBe('5')
    expect(dur.max).toBe('10')
    expect(dur.step).toBe('5')

    fireEvent.change(document.getElementById('mm-video-model') as HTMLInputElement,
      { target: { value: 'kling-4.5-preview' } })
    dur = document.getElementById('mm-video-duration') as HTMLInputElement
    expect(dur.min).toBe('3')
    expect(dur.max).toBe('45')
    expect(dur.step).toBe('1')
    fireEvent.change(dur, { target: { value: '3' } })
    fireEvent.click(screen.getAllByRole('button', { name: '保存' })[0])
    await waitFor(() => expect(screen.getByText('已保存')).toBeTruthy())
    expect(putBody().video_gen.duration).toBe(3)
  })
})
