// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { FlowPanel } from '../components/FlowPanel'
import { CollabPanel } from '../components/CollabPanel'
import { sessionStore } from '../store/session'
import { pipelineStore } from '../store/pipeline'
import { messagesStore } from '../store/messages'
import { subtasksStore } from '../store/subtasks'
import { collabStore, collabEventToStore } from '../store/collab'
import { apiFetch } from '../api'

vi.mock('../api', () => ({ apiFetch: vi.fn() }))
vi.mock('../hooks/ws-manager', () => ({ send: vi.fn(), subscribeEvent: vi.fn(() => () => {}) }))
vi.mock('../store/dialog', () => ({
  confirmDialog: vi.fn(() => Promise.resolve(true)),
  toast: vi.fn(),
}))

const apiFetchMock = vi.mocked(apiFetch)

const SNAPSHOT = {
  run_id: 'RUN_1', status: 'STAGE_EXECUTION', revision: 5,
  skill_id: 'collaboration-workflow', skill_version: '1.0',
  handoff_status: 'frozen',
  stages: [{
    stage_id: 'S1', status: 'EXECUTION', revision: 2,
    work_packages: [{
      work_package_id: 'S1-W1', status: 'RUNNING', revision: 3,
      attempt_count: 1, title: '实现模块', assigned_role: 'main',
      contract_revision: 1, depends_on: [],
      change_records: [{ op_type: 'register_backup', target_path: 'E:/prod/a.py' }],
    }],
  }],
  open_decisions: [{ id: 'D1', question: '是否扩容？', options: ['是', '否'], status: 'open', revision: 1 }],
  stage_digests: [{ stage_id: 'S0', conclusion: '阶段完成', verified_work_packages: ['S0-W1'], revision: 1 }],
  execution_leases: [{ operation_key: 'RUN_1:S1-W1:1:main', wp_id: 'S1-W1', status: 'active', updated_at: 1 }],
}

function okStatus(payload: Record<string, unknown>) {
  return { ok: true, json: async () => payload } as Response
}

beforeEach(() => {
  vi.clearAllMocks()
  apiFetchMock.mockResolvedValue(okStatus({ ok: true, active: false }))
  sessionStore.set({
    flowCollapsed: false,
    flowTab: 'prop',
    flowByConv: {},
    activeConvId: 'c1',
    activeThinkingSegIds: [],
  })
  pipelineStore.set({ running: false, activeRole: 'main', confirm: null, planList: [] })
  messagesStore.set({ byConv: {} })
  subtasksStore.set({ byId: {}, order: [] })
  collabStore.set({})
})

afterEach(() => {
  cleanup()
})

describe('collab store + 事件接线', () => {
  it('收到 skill_state_emitted 事件后发起 /api/collab/status 拉取并入库', async () => {
    apiFetchMock.mockResolvedValue(okStatus({ ok: true, active: true, run_id: 'RUN_1', snapshot: SNAPSHOT }))
    await act(async () => {
      collabEventToStore({ conversation_id: 'c1' })
    })
    await waitFor(() => {
      expect(apiFetchMock).toHaveBeenCalledWith(expect.stringContaining('/api/collab/status'))
    })
    expect(collabStore.get()['c1']?.active).toBe(true)
    expect(collabStore.get()['c1']?.snapshot?.run_id).toBe('RUN_1')
  })
})

describe('CollabPanel 渲染', () => {
  it('渲染 run 状态、阶段列表、WP 状态/角色/attempt/change_records 摘要', async () => {
    apiFetchMock.mockResolvedValue(okStatus({ ok: true, active: true, run_id: 'RUN_1', snapshot: SNAPSHOT }))
    render(<CollabPanel convId="c1" />)
    await waitFor(() => expect(screen.getByTestId('collab-panel')).toBeTruthy())
    expect(screen.getByTestId('collab-run-status').textContent).toBe('STAGE_EXECUTION')
    expect(screen.getByTestId('stage-S1')).toBeTruthy()
    const wp = screen.getByTestId('wp-S1-W1')
    expect(wp.textContent).toContain('实现模块')
    expect(wp.textContent).toContain('实施中')
    expect(wp.textContent).toContain('角色 main')
    expect(wp.textContent).toContain('尝试 1')
    expect(screen.getByText('S0（rev 1）：阶段完成')).toBeTruthy()
    expect(screen.getByText('是否扩容？')).toBeTruthy()
    const lease = document.querySelector('.collab-lease')
    expect(lease?.textContent).toContain('S1-W1')
    expect(lease?.textContent).toContain('active')
  })

  it('无快照（未激活）时显示未激活提示', async () => {
    apiFetchMock.mockResolvedValue(okStatus({ ok: true, active: false }))
    render(<CollabPanel convId="c1" />)
    await waitFor(() => expect(screen.getByTestId('collab-inactive')).toBeTruthy())
    expect(screen.getByTestId('collab-inactive').textContent).toContain('未激活')
  })
})

describe('FlowPanel 工作流页签', () => {
  it('点击「工作流」页签切换并挂载 CollabPanel（发起数据加载）', async () => {
    apiFetchMock.mockResolvedValue(okStatus({ ok: true, active: true, run_id: 'RUN_1', snapshot: SNAPSHOT }))
    render(<FlowPanel />)
    const tabBtn = screen.getAllByRole('button', { name: '工作流' }).find(
      (b) => b.className === 'fp-tab'
    )
    expect(tabBtn).toBeTruthy()
    fireEvent.click(tabBtn as HTMLElement)
    expect(sessionStore.get().flowTab).toBe('collab')
    await waitFor(() => expect(apiFetchMock).toHaveBeenCalledWith(expect.stringContaining('/api/collab/status')))
    expect(screen.getByTestId('collab-panel')).toBeTruthy()
  })
})

describe('工作流进度卡片（计划进度样式）', () => {
  it('渲染标题/计数/进度条；完成打钩、进行中省略号；不显示阶段类型/执行角色/验收信息', async () => {
    apiFetchMock.mockImplementation((url: unknown) => {
      const u = String(url)
      if (u.includes('/api/skills/flow-status')) {
        return Promise.resolve(okStatus({
          active: true, name: '协作分工',
          stages: [
            { id: 's1', title: '需求收集与分析', type: 'plan', role: 'expert', accept_role: 'expert', accept: false, current: false, done: true },
            { id: 's2', title: '任务实施', type: 'task', role: 'expert', accept_role: 'expert', current: true, done: false },
            { id: 's3', title: '总结', type: 'task', role: 'expert', accept_role: 'expert', current: false, done: true, verdict: 'fail' },
          ],
        }) as Response)
      }
      return Promise.resolve(okStatus({ ok: true, active: false }) as Response)
    })
    render(<CollabPanel convId="c1" />)
    await waitFor(() => expect(screen.getByTestId('skill-flow')).toBeTruthy())
    expect(screen.getByText('工作流进度')).toBeTruthy()
    expect(screen.getByText('2/3')).toBeTruthy()
    expect(document.querySelector('.plan-todo-fill')).toBeTruthy()
    const doneItem = screen.getByTestId('skill-stage-s1')
    expect(doneItem.className).toContain('done')
    expect(doneItem.querySelector('.plan-todo-check')?.textContent).toBe('✓')
    expect(doneItem.querySelector('.plan-todo-step')?.textContent).toContain('需求收集与分析')
    expect(doneItem.textContent).not.toContain('无需验收')
    expect(doneItem.textContent).not.toContain('计划')
    expect(doneItem.textContent).not.toContain('执行')
    const failed = screen.getByTestId('skill-stage-s3')
    expect(failed.querySelector('.plan-todo-check')?.textContent).toBe('✓')
    expect(failed.textContent).not.toContain('验收未通过')
    expect(document.querySelector('.plan-todo-status.fail')).toBeNull()
    expect(document.querySelector('.plan-todo-v')).toBeNull()
    const cur = screen.getByTestId('skill-stage-s2')
    expect(cur.querySelector('.plan-todo-check')?.textContent).toBe('…')
    expect(cur.querySelector('.plan-todo-status')?.textContent).toBe('进行中')
  })

  it('全部阶段完成后标题切换为已全部完成', async () => {
    apiFetchMock.mockImplementation((url: unknown) => {
      const u = String(url)
      if (u.includes('/api/skills/flow-status')) {
        return Promise.resolve(okStatus({
          active: true, name: '协作分工',
          stages: [
            { id: 's1', title: '需求收集与分析', type: 'plan', role: 'expert', accept_role: 'expert', accept: false, current: false, done: true },
            { id: 's2', title: '总结', type: 'task', role: 'expert', accept_role: 'expert', current: false, done: true },
          ],
        }) as Response)
      }
      return Promise.resolve(okStatus({ ok: true, active: false }) as Response)
    })
    render(<CollabPanel convId="c1" />)
    await waitFor(() => expect(screen.getByTestId('skill-flow')).toBeTruthy())
    expect(screen.getByText('工作流 · 已全部完成')).toBeTruthy()
    expect(screen.getByText('2/2')).toBeTruthy()
  })
})

describe('CollabPanel 恢复能力', () => {
  it('重新挂载后重新拉取快照（恢复）', async () => {
    apiFetchMock.mockResolvedValue(okStatus({ ok: true, active: true, run_id: 'RUN_1', snapshot: SNAPSHOT }))
    const { unmount } = render(<CollabPanel convId="c1" />)
    await waitFor(() => expect(screen.getByTestId('collab-panel')).toBeTruthy())
    unmount()
    render(<CollabPanel convId="c1" />)
    await waitFor(() => expect(apiFetchMock.mock.calls.length).toBeGreaterThanOrEqual(2))
    expect(screen.getByTestId('collab-panel')).toBeTruthy()
  })

  it('conversation_id 切换隔离：per-conv 快照互不污染并按新会话拉取', async () => {
    apiFetchMock.mockResolvedValue(okStatus({ ok: true, active: true, run_id: 'RUN_1', snapshot: SNAPSHOT }))
    const { rerender } = render(<CollabPanel convId="c1" />)
    await waitFor(() => expect(screen.getByTestId('collab-panel')).toBeTruthy())
    apiFetchMock.mockResolvedValue(okStatus({ ok: true, active: false }))
    rerender(<CollabPanel convId="c2" />)
    await waitFor(() => expect(screen.getByTestId('collab-inactive')).toBeTruthy())
    expect(apiFetchMock).toHaveBeenCalledWith(expect.stringContaining('conversation_id=c2'))
    expect(collabStore.get()['c1']?.active).toBe(true)
    expect(collabStore.get()['c2']?.active).toBe(false)
  })

  it('卸载后停止轮询（定时器清理）', async () => {
    vi.useFakeTimers()
    try {
      apiFetchMock.mockResolvedValue(okStatus({ ok: true, active: true, run_id: 'RUN_1', snapshot: SNAPSHOT }))
      const { unmount } = render(<CollabPanel convId="c1" />)
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      const callsAfterMount = apiFetchMock.mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
      expect(apiFetchMock.mock.calls.length).toBeGreaterThan(callsAfterMount)
      unmount()
      const callsAfterUnmount = apiFetchMock.mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(15000) })
      expect(apiFetchMock.mock.calls.length).toBe(callsAfterUnmount)
    } finally {
      vi.useRealTimers()
    }
  })

  it('请求失败后仍可经事件触发恢复拉取', async () => {
    apiFetchMock.mockRejectedValueOnce(new Error('network down'))
    render(<CollabPanel convId="c1" />)
    await waitFor(() => expect(screen.getByTestId('collab-inactive')).toBeTruthy())
    apiFetchMock.mockResolvedValue(okStatus({ ok: true, active: true, run_id: 'RUN_1', snapshot: SNAPSHOT }))
    await act(async () => {
      collabEventToStore({ conversation_id: 'c1' })
    })
    await waitFor(() => expect(screen.getByTestId('collab-panel')).toBeTruthy())
  })
})
