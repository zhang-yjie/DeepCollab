// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { SettingsPanel } from '../components/SettingsPanel'
import { apiFetch, testDatabaseConnection } from '../api'
import { confirmDialog } from '../store/dialog'

vi.mock('../api', () => ({
  apiFetch: vi.fn(),
  fetchSkills: vi.fn(),
  reloadSkills: vi.fn(),
  setSkillState: vi.fn(),
  deleteSkill: vi.fn(),
  testDatabaseConnection: vi.fn(),
}))
vi.mock('../store/dialog', () => ({
  confirmDialog: vi.fn(() => Promise.resolve(true)),
  toast: vi.fn(),
}))

const apiFetchMock = vi.mocked(apiFetch)
const dbTestMock = vi.mocked(testDatabaseConnection)
const confirmMock = vi.mocked(confirmDialog)

const DB_TYPES = [
  { type: 'mysql', label: 'MySQL', implemented: true },
  { type: 'postgresql', label: 'PostgreSQL', implemented: false },
  { type: 'oracle', label: 'Oracle', implemented: false },
  { type: 'redis', label: 'Redis', implemented: false },
  { type: 'mongodb', label: 'MongoDB', implemented: false },
]

const DB_CONN = {
  id: 'db-1', name: '生产只读', type: 'mysql', host: '10.0.0.5', port: 3306,
  user: 'reader', password: '****t-pw', database: 'app', charset: 'utf8mb4',
  max_rows: 200, timeout_s: 15, readonly: true, enabled: true,
}

const CONFIG = {
  roles: {}, providers: [], scenes: {}, trace_enabled: false,
  databases: { connections: [DB_CONN], max_rows: 200, timeout_s: 15, types: DB_TYPES },
}

let backendConfig: typeof CONFIG

beforeEach(() => {
  vi.clearAllMocks()
  backendConfig = JSON.parse(JSON.stringify(CONFIG)) as typeof CONFIG
  apiFetchMock.mockImplementation(((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/config') && init?.method === 'PUT') {
      const body = JSON.parse(String(init.body)) as { databases?: { connections?: typeof DB_CONN[] } }
      backendConfig = {
        ...backendConfig,
        databases: { ...backendConfig.databases, connections: body.databases?.connections ?? [] },
      }
      return Promise.resolve({ ok: true, json: async () => ({ ok: true, config: backendConfig }) } as Response)
    }
    let data: unknown = {}
    if (url.startsWith('/api/config')) data = backendConfig
    else if (url.startsWith('/api/knowledge/status')) data = { total: 0 }
    else if (url.startsWith('/api/memory-items')) data = { ok: true, confirmed: [], pending: [] }
    else if (url.startsWith('/api/skills')) data = { ok: true, skills: [], load_errors: [] }
    return Promise.resolve({ ok: true, json: async () => data } as Response)
  }) as typeof apiFetch)
  dbTestMock.mockResolvedValue({ ok: true, message: '连接成功', version: '8.0.36', database: 'app', elapsed_ms: 5 })
  confirmMock.mockResolvedValue(true)
})

afterEach(() => {
  cleanup()
})

async function openDatabaseTab() {
  render(<SettingsPanel onClose={() => undefined} />)
  fireEvent.click(await screen.findByRole('button', { name: '数据库' }))
  await screen.findByDisplayValue('生产只读')
}

describe('设置-数据库页签', () => {
  it('渲染已有连接的类型、主机与库名', async () => {
    await openDatabaseTab()
    expect(screen.getByDisplayValue('生产只读')).toBeTruthy()
    expect((document.querySelector('.provider-card select') as HTMLSelectElement).value).toBe('mysql')
    expect(screen.getByDisplayValue('10.0.0.5')).toBeTruthy()
    expect((document.querySelector('.provider-card input[type="number"]') as HTMLInputElement).value).toBe('3306')
    expect(screen.getByDisplayValue('app')).toBeTruthy()
    expect(screen.getByText('已启用')).toBeTruthy()
  })

  it('连接卡片字段双列排布，类型字段独占整行', async () => {
    await openDatabaseTab()
    expect(document.querySelector('.st-grid2')).toBeNull()
    const fields = document.querySelector('.provider-card .provider-fields.db-fields')
    expect(fields).toBeTruthy()
    const rows = Array.from(fields?.querySelectorAll(':scope > .st-row') ?? [])
    expect(rows.length).toBe(9)
    expect(rows[0]?.classList.contains('db-field-full')).toBe(true)
    expect(rows.filter((r) => r.classList.contains('db-field-full')).length).toBe(1)
    expect(document.querySelector('.provider-card .provider-card-head')).toBeTruthy()
  })

  it('类型下拉包含预留库且未实现项被禁用', async () => {
    await openDatabaseTab()
    const options = screen.getAllByRole('option') as HTMLOptionElement[]
    expect(options.map((o) => o.textContent)).toContain('MySQL')
    const redis = options.find((o) => (o.textContent ?? '').includes('Redis'))
    expect(redis).toBeTruthy()
    expect((redis as HTMLOptionElement).disabled).toBe(true)
  })

  it('新建连接按钮追加一张空连接卡片', async () => {
    await openDatabaseTab()
    fireEvent.click(screen.getByLabelText('新建数据库连接'))
    await screen.findByDisplayValue('新连接')
    expect(screen.getByLabelText('测试连接 新连接')).toBeTruthy()
  })

  it('测试连接调用后端并显示成功结果', async () => {
    await openDatabaseTab()
    fireEvent.click(screen.getByLabelText('测试连接 生产只读'))
    await waitFor(() => expect(dbTestMock).toHaveBeenCalled())
    expect(dbTestMock.mock.calls[0][0]).toMatchObject({ id: 'db-1', host: '10.0.0.5' })
    await screen.findByText(/连接成功（8.0.36）/)
  })

  it('测试连接失败时显示错误文案', async () => {
    dbTestMock.mockResolvedValue({ ok: false, message: "Can't connect to MySQL server" })
    await openDatabaseTab()
    fireEvent.click(screen.getByLabelText('测试连接 生产只读'))
    await screen.findByText(/连接失败：Can't connect to MySQL server/)
  })

  it('删除连接先弹确认框，确认后卡片消失', async () => {
    await openDatabaseTab()
    fireEvent.click(screen.getByLabelText('删除连接 生产只读'))
    await waitFor(() => expect(confirmMock).toHaveBeenCalled())
    await waitFor(() => expect(screen.queryByDisplayValue('生产只读')).toBeNull())
    expect(screen.getByText(/暂无连接/)).toBeTruthy()
  })

  it('停用按钮切换连接启用状态', async () => {
    await openDatabaseTab()
    fireEvent.click(screen.getByLabelText('停用连接 生产只读'))
    await screen.findByText('已停用')
    expect(screen.getByLabelText('启用连接 生产只读')).toBeTruthy()
  })

  it('保存时把连接列表放进请求体', async () => {
    await openDatabaseTab()
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => {
      const put = apiFetchMock.mock.calls.find(
        (c) => String(c[0]).startsWith('/api/config') && (c[1] as RequestInit | undefined)?.method === 'PUT',
      )
      expect(put).toBeTruthy()
      const body = JSON.parse(String((put?.[1] as RequestInit).body))
      expect(body.databases.connections).toHaveLength(1)
      expect(body.databases.connections[0].name).toBe('生产只读')
      expect(body.databases.connections[0].password).toBe('****t-pw')
    })
  })

  it('保存后重新打开设置仍显示已保存的连接', async () => {
    await openDatabaseTab()
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await screen.findByText('已保存')
    cleanup()
    await openDatabaseTab()
    expect(screen.getByDisplayValue('生产只读')).toBeTruthy()
    expect(screen.queryByText(/暂无连接/)).toBeNull()
  })

  it('后端返回的配置缺少 databases 时提示未保存且保留本地连接', async () => {
    apiFetchMock.mockImplementation(((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.startsWith('/api/config') && init?.method === 'PUT') {
        return Promise.resolve({
          ok: true,
          json: async () => ({ ok: true, config: { roles: {}, providers: [], scenes: {} } }),
        } as Response)
      }
      let data: unknown = {}
      if (url.startsWith('/api/config')) data = CONFIG
      else if (url.startsWith('/api/knowledge/status')) data = { total: 0 }
      else if (url.startsWith('/api/memory-items')) data = { ok: true, confirmed: [], pending: [] }
      else if (url.startsWith('/api/skills')) data = { ok: true, skills: [], load_errors: [] }
      return Promise.resolve({ ok: true, json: async () => data } as Response)
    }) as typeof apiFetch)
    await openDatabaseTab()
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await screen.findByText(/数据库配置未保存/)
    expect(screen.getByDisplayValue('生产只读')).toBeTruthy()
  })
})
