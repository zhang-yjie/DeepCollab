// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { SettingsPanel } from '../components/SettingsPanel'
import { apiFetch, deleteSkill, fetchSkills, reloadSkills, setSkillState, type SkillItem } from '../api'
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
const fetchSkillsMock = vi.mocked(fetchSkills)
const reloadSkillsMock = vi.mocked(reloadSkills)
const setSkillStateMock = vi.mocked(setSkillState)
const deleteSkillMock = vi.mocked(deleteSkill)
const confirmMock = vi.mocked(confirmDialog)

const BUILTIN_SKILL: SkillItem = {
  id: 'collaboration-workflow', name: '协作工作流', description: '多角色协作状态机',
  version: '1.0', kind: 'state_machine', origin: 'builtin', disabled: false, active_instances: 0,
  triggers: ['协作分工'],
}
const USER_SKILL: SkillItem = {
  id: 'my-skill', name: '我的技能', description: '用户自定义技能',
  version: '2.0', kind: 'normal', origin: 'user', disabled: false, active_instances: 1,
}

beforeEach(() => {
  vi.clearAllMocks()
  apiFetchMock.mockImplementation(((input: RequestInfo | URL) => {
    const url = String(input)
    let data: unknown = {}
    if (url.startsWith('/api/config')) data = { roles: {}, providers: [], scenes: {}, trace_enabled: false }
    else if (url.startsWith('/api/knowledge/status')) data = { total: 0 }
    else if (url.startsWith('/api/memory-items')) data = { ok: true, confirmed: [], pending: [] }
    return Promise.resolve({ ok: true, json: async () => data } as Response)
  }) as typeof apiFetch)
  fetchSkillsMock.mockResolvedValue({
    ok: true, skills: [BUILTIN_SKILL, USER_SKILL], load_errors: [],
    state_file_error: '', user_dir: 'D:/data/skills',
  })
  reloadSkillsMock.mockResolvedValue({ ok: true })
  setSkillStateMock.mockResolvedValue({ ok: true })
  deleteSkillMock.mockResolvedValue({ ok: true })
  confirmMock.mockResolvedValue(true)
})

afterEach(() => {
  cleanup()
})

async function openSkillsTab() {
  render(<SettingsPanel onClose={() => undefined} />)
  fireEvent.click(await screen.findByRole('button', { name: '技能' }))
  await screen.findByText('协作工作流')
}

describe('设置-技能页签', () => {
  it('渲染名称/描述/来源徽标，切页签时拉取技能清单', async () => {
    await openSkillsTab()
    expect(fetchSkillsMock).toHaveBeenCalled()
    expect(screen.getByText('我的技能')).toBeTruthy()
    expect(screen.getByText('用户自定义技能')).toBeTruthy()
    expect(screen.getByText('内置')).toBeTruthy()
    expect(screen.getByText('用户')).toBeTruthy()
    expect(screen.getByText('运行中（1）')).toBeTruthy()
  })

  it('技能卡片显示触发词徽标', async () => {
    await openSkillsTab()
    expect(screen.getByText('触发词：协作分工')).toBeTruthy()
  })

  it('用户技能显示启停开关并调用 PUT state', async () => {
    await openSkillsTab()
    fireEvent.click(screen.getByLabelText('禁用技能 my-skill'))
    await waitFor(() => expect(setSkillStateMock).toHaveBeenCalledWith('my-skill', false))
  })

  it('删除按钮弹确认框，确认后调用 DELETE', async () => {
    await openSkillsTab()
    fireEvent.click(screen.getByLabelText('删除技能 my-skill'))
    await waitFor(() => {
      expect(confirmMock).toHaveBeenCalled()
      expect(deleteSkillMock).toHaveBeenCalledWith('my-skill')
    })
  })

  it('内置技能无启停/删除按钮', async () => {
    await openSkillsTab()
    expect(screen.queryByLabelText('禁用技能 collaboration-workflow')).toBeNull()
    expect(screen.queryByLabelText('删除技能 collaboration-workflow')).toBeNull()
  })

  it('重载按钮调用 reload API 后刷新列表', async () => {
    await openSkillsTab()
    fireEvent.click(screen.getByLabelText('重载技能'))
    await waitFor(() => expect(reloadSkillsMock).toHaveBeenCalled())
    await waitFor(() => expect(fetchSkillsMock).toHaveBeenCalledTimes(2))
  })
})
