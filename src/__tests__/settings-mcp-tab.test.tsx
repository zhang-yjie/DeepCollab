// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { SettingsPanel } from '../components/SettingsPanel'
import {
  apiFetch,
  connectMcpServer,
  discoverMcpServers,
  disconnectMcpServer,
  fetchMcpServers,
  saveMcpServers,
} from '../api'
import { confirmDialog } from '../store/dialog'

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
const saveMcpMock = vi.mocked(saveMcpServers)
const connectMcpMock = vi.mocked(connectMcpServer)
const disconnectMcpMock = vi.mocked(disconnectMcpServer)
const discoverMock = vi.mocked(discoverMcpServers)
const confirmMock = vi.mocked(confirmDialog)

const SERVER = {
  server: 'github',
  label: 'GitHub',
  enabled: true,
  transport: 'stdio',
  url: '',
  resolved_url: '',
  executable: 'npx',
  args: ['-y', '@modelcontextprotocol/server-github'],
  call_timeout_s: 20,
  env_keys: ['GITHUB_TOKEN'],
  env_masked: { GITHUB_TOKEN: '****alue' },
  connected: false,
  pid: null as number | null,
  tools: [] as string[],
  stderr_tail: [] as string[],
  last_error: '',
}

beforeEach(() => {
  vi.clearAllMocks()
  apiFetchMock.mockImplementation(((input: RequestInfo | URL) => {
    const url = String(input)
    let data: unknown = {}
    if (url.startsWith('/api/config')) data = { roles: {}, providers: [], scenes: {}, trace_enabled: false }
    else if (url.startsWith('/api/knowledge/status')) data = { total: 0 }
    else if (url.startsWith('/api/memory-items')) data = { ok: true, confirmed: [], pending: [] }
    else if (url.startsWith('/api/skills')) data = { ok: true, skills: [], load_errors: [] }
    return Promise.resolve({ ok: true, json: async () => data } as Response)
  }) as typeof apiFetch)
  fetchMcpMock.mockResolvedValue({ ok: true, servers: [SERVER] })
  saveMcpMock.mockResolvedValue({ ok: true, servers: [SERVER], disconnected: [] })
  connectMcpMock.mockResolvedValue({ ok: true, server: 'github', status: 'connected' })
  disconnectMcpMock.mockResolvedValue({ ok: true, disconnected: true })
  discoverMock.mockResolvedValue({ ok: true, servers: [] })
  confirmMock.mockResolvedValue(true)
})

afterEach(() => {
  cleanup()
})

async function openMcpTab() {
  render(<SettingsPanel onClose={() => undefined} />)
  fireEvent.click(await screen.findByRole('button', { name: 'MCP' }))
  await screen.findByDisplayValue('GitHub')
}

describe('设置-MCP 页签', () => {
  it('渲染已有服务、可执行文件与未连接状态', async () => {
    await openMcpTab()
    expect(screen.getByDisplayValue('GitHub')).toBeTruthy()
    expect(screen.getByDisplayValue('npx')).toBeTruthy()
    expect(screen.getByText('未连接')).toBeTruthy()
    expect(screen.getByRole('button', { name: '连接服务 GitHub' })).toBeTruthy()
  })

  it('切换为 http 后填地址，保存时提交 transport 与 url 且不带可执行文件', async () => {
    await openMcpTab()
    fireEvent.change(screen.getByLabelText('传输方式 GitHub'), { target: { value: 'http' } })
    const urlInput = await screen.findByLabelText('服务地址 GitHub')
    fireEvent.change(urlInput, { target: { value: 'http://127.0.0.1:64342/stream' } })
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(saveMcpMock).toHaveBeenCalled())
    const spec = saveMcpMock.mock.calls[0][0][0]
    expect(spec.transport).toBe('http')
    expect(spec.url).toBe('http://127.0.0.1:64342/stream')
    expect(spec.executable).toBe('')
    expect(spec.args).toEqual([])
    expect(spec.env).toEqual({})
  })

  it('探测本机后把发现的地址回填到地址框', async () => {
    discoverMock.mockResolvedValue({
      ok: true,
      servers: [{
        url: 'http://127.0.0.1:64342/stream',
        port: 64342,
        name: 'IntelliJ IDEA MCP Server',
        version: '2026.3.1',
      }],
    })
    await openMcpTab()
    fireEvent.change(screen.getByLabelText('传输方式 GitHub'), { target: { value: 'http' } })
    fireEvent.click(await screen.findByRole('button', { name: '探测本机' }))
    await waitFor(() => expect(discoverMock).toHaveBeenCalled())
    await waitFor(() => {
      const input = screen.getByLabelText('服务地址 GitHub') as HTMLInputElement
      expect(input.value).toBe('http://127.0.0.1:64342/stream')
    })
  })

  it('环境变量以掩码回填，保存时原样提交掩码值', async () => {
    await openMcpTab()
    const envBox = screen.getByLabelText('环境变量 GitHub') as HTMLTextAreaElement
    expect(envBox.value).toBe('GITHUB_TOKEN=****alue')
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(saveMcpMock).toHaveBeenCalled())
    const payload = saveMcpMock.mock.calls[0][0]
    expect(payload[0].id).toBe('github')
    expect(payload[0].env).toEqual({ GITHUB_TOKEN: '****alue' })
    expect(payload[0].args).toEqual(['-y', '@modelcontextprotocol/server-github'])
  })

  it('连接前先保存配置，确认门通过后带 confirmed 重发', async () => {
    connectMcpMock
      .mockResolvedValueOnce({ ok: false, server: 'github', status: 'confirm_required', detail: '可执行文件：npx' })
      .mockResolvedValueOnce({ ok: true, server: 'github', status: 'connected' })
    await openMcpTab()
    fireEvent.click(screen.getByRole('button', { name: '连接服务 GitHub' }))
    await waitFor(() => expect(connectMcpMock).toHaveBeenCalledTimes(2))
    expect(saveMcpMock).toHaveBeenCalled()
    expect(connectMcpMock.mock.calls[0]).toEqual(['github', false])
    expect(connectMcpMock.mock.calls[1]).toEqual(['github', true])
    expect(confirmMock).toHaveBeenCalled()
  })

  it('确认框拒绝时不再发第二次连接', async () => {
    confirmMock.mockResolvedValue(false)
    connectMcpMock.mockResolvedValueOnce({ ok: false, server: 'github', status: 'confirm_required', detail: 'x' })
    await openMcpTab()
    fireEvent.click(screen.getByRole('button', { name: '连接服务 GitHub' }))
    await waitFor(() => expect(confirmMock).toHaveBeenCalled())
    expect(connectMcpMock).toHaveBeenCalledTimes(1)
  })

  it('已连接时展示 pid 与工具，断开按钮调用断开接口', async () => {
    fetchMcpMock.mockResolvedValue({
      ok: true,
      servers: [{ ...SERVER, connected: true, pid: 4321, tools: ['mcp__github__search'] }],
    })
    await openMcpTab()
    expect(screen.getByText('已连接（pid 4321）')).toBeTruthy()
    expect(screen.getByText('mcp__github__search')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '断开服务 GitHub' }))
    await waitFor(() => expect(disconnectMcpMock).toHaveBeenCalledWith('github'))
  })

  it('新建服务追加一张空卡片', async () => {
    await openMcpTab()
    fireEvent.click(screen.getByRole('button', { name: '新建服务' }))
    await waitFor(() => expect(screen.getAllByPlaceholderText('服务名称')).toHaveLength(2))
  })

  it('删除服务先弹确认框，确认后卡片消失', async () => {
    await openMcpTab()
    fireEvent.click(screen.getByRole('button', { name: '删除服务 GitHub' }))
    await waitFor(() => expect(confirmMock).toHaveBeenCalled())
    await waitFor(() => expect(screen.queryByDisplayValue('GitHub')).toBeNull())
  })

  it('展示 last_error 与 stderr 尾部', async () => {
    fetchMcpMock.mockResolvedValue({
      ok: true,
      servers: [{ ...SERVER, last_error: '进程已退出（code=1）', stderr_tail: ['boot line'] }],
    })
    await openMcpTab()
    expect(screen.getByText('进程已退出（code=1）')).toBeTruthy()
    expect(screen.getByText(/stderr（最近 1 行）/)).toBeTruthy()
  })

  it('新建服务未填 ID 时连接给出提示且不发请求', async () => {
    await openMcpTab()
    fireEvent.click(screen.getByRole('button', { name: '新建服务' }))
    fireEvent.click(await screen.findByRole('button', { name: '连接服务 新服务' }))
    await screen.findByText('请先填写服务 ID 再连接')
    expect(connectMcpMock).not.toHaveBeenCalled()
  })

  it('保存失败时展示后端错误原文', async () => {
    saveMcpMock.mockResolvedValue({ ok: false, error: 'MCP 配置非法：id 只允许字母数字下划线连字符（1-64）' })
    await openMcpTab()
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    await screen.findByText('MCP 配置非法：id 只允许字母数字下划线连字符（1-64）')
  })
})
