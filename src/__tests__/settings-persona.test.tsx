// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { SettingsPanel } from '../components/SettingsPanel'
import { apiFetch, fetchMcpServers } from '../api'

vi.mock('../api', () => ({
  apiFetch: vi.fn(),
  fetchSkills: vi.fn(),
  reloadSkills: vi.fn(),
  setSkillState: vi.fn(),
  deleteSkill: vi.fn(),
  testDatabaseConnection: vi.fn(),
  fetchMcpServers: vi.fn(),
  saveMcpServers: vi.fn(),
  connectMcpServer: vi.fn(),
  disconnectMcpServer: vi.fn(),
  connectAllMcpServers: vi.fn(),
  discoverMcpServers: vi.fn(),
}))
vi.mock('../store/dialog', () => ({
  confirmDialog: vi.fn(() => Promise.resolve(true)),
  toast: vi.fn(),
}))

const apiFetchMock = vi.mocked(apiFetch)
const fetchMcpMock = vi.mocked(fetchMcpServers)

const PERSONAS = { main: '你是大哥', expert: '', worker: '', subtask: '', inspector: '' }
let putPersonas: Array<Record<string, string>> = []

beforeEach(() => {
  vi.clearAllMocks()
  putPersonas = []
  apiFetchMock.mockImplementation(((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const method = String(init?.method ?? 'GET').toUpperCase()
    let data: unknown = {}
    if (url.startsWith('/api/personas')) {
      if (method === 'PUT') {
        putPersonas.push(JSON.parse(String(init?.body ?? '{}')).personas)
        data = { ok: true, personas: PERSONAS }
      } else {
        data = { personas: PERSONAS }
      }
    } else if (url.startsWith('/api/config')) {
      data = method === 'PUT'
        ? { ok: true, config: { roles: {}, providers: [], scenes: {}, trace_enabled: false } }
        : { roles: {}, providers: [], scenes: {}, trace_enabled: false }
    } else if (url.startsWith('/api/knowledge/status')) data = { total: 0 }
    else if (url.startsWith('/api/memory-items')) data = { ok: true, confirmed: [], pending: [] }
    else if (url.startsWith('/api/skills')) data = { ok: true, skills: [], load_errors: [] }
    return Promise.resolve({ ok: true, json: async () => data } as Response)
  }) as typeof apiFetch)
  fetchMcpMock.mockResolvedValue({ ok: true, servers: [] })
})

afterEach(() => {
  cleanup()
})

async function openPanel() {
  render(<SettingsPanel onClose={() => undefined} />)
  await screen.findByRole('button', { name: '保存' })
}

const box = (key: string) => document.getElementById(`persona-${key}`) as HTMLTextAreaElement

describe('设置-高级设置-角色人设', () => {
  it('列出五个角色的人设编辑框，恢复的四个初始为空', async () => {
    await openPanel()
    for (const key of ['main', 'expert', 'worker', 'subtask', 'inspector']) {
      expect(box(key)).toBeTruthy()
    }
    expect(box('main').value).toBe('你是大哥')
    expect(box('expert').value).toBe('')
    expect(box('worker').value).toBe('')
    expect(box('subtask').value).toBe('')
    expect(box('inspector').value).toBe('')
  })

  it('高级设置不再出现上下文组装速览', async () => {
    await openPanel()
    expect(screen.queryByText(/上下文组装速览/)).toBeNull()
  })

  it('编辑人设后点保存，把全部角色正文原样提交到人设接口', async () => {
    await openPanel()
    fireEvent.change(box('expert'), { target: { value: '你是专家，先读代码再下结论。' } })
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(putPersonas.length).toBeGreaterThan(0))
    expect(putPersonas[0].expert).toBe('你是专家，先读代码再下结论。')
    expect(putPersonas[0].main).toBe('你是大哥')
    expect(putPersonas[0].inspector).toBe('')
  })
})
