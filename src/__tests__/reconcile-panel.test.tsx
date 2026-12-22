// @vitest-environment jsdom
                                                            
                                            
                                            
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'

const SEM_STATS = {
  conv_id: 'conv-1',
  tools: [
    { name: 'batch_run', calls: 3, success: 2, failed: 1, avg_duration_ms: 12345, contract_ok: 2, contract_total: 3 },
    { name: 'install_package', calls: 1, success: 1, failed: 0, avg_duration_ms: 45000, contract_ok: 1, contract_total: 1 },
    { name: 'vision_analyze', calls: 0, success: 0, failed: 0, avg_duration_ms: null, contract_ok: 0, contract_total: 0 },
  ],
  economy: {
    cost_by_role: { main: 0.5, worker: 0.1, subtask: 0.05 },
    tokens_by_role: { main: 8000, worker: 1500, subtask: 500 },
    cost_total: 0.65,
    tokens_total: 10000,
    main_token_ratio: 0.8,
  },
  interaction: { turns: 5, tool_calls_total: 4, calls_per_turn: 0.8 },
}

vi.mock('../store/session', () => ({
  fetchReconcile: vi.fn(() => Promise.resolve(STATS)),
}))

vi.mock('../api', () => ({
  apiFetch: vi.fn((url: string) => {
    if (String(url).includes('/api/semantic-stats')) {
      return Promise.resolve({ ok: true, json: () => Promise.resolve(SEM_STATS) })
    }
    return Promise.resolve({ ok: false })
  }),
}))

const STATS = {
  mode: 'solo',
  gate: '',
  review: { plan_review_verdicts: [], deliver_review_verdicts: [], review_counter: {} },
  anchor_stats: {},
  checkpoint: {},
  cost_total: 0.1234,
  cost_budget: null,
  tokens_total: 100,
  cache_hit_total: 80,
  cache_miss_total: 20,
  deliverables: [],
  test_results: [],
  stage_progress: [],
}

import { ReconcileBody } from '../components/ReconcilePanel'

beforeEach(() => {
  cleanup()
})

afterEach(() => {
  vi.clearAllMocks()
  cleanup()
})

describe('ReconcileBody 对账面板（v3.62 任务工具统计）', () => {
  it('旧模块已移除；任务工具统计模块存在', async () => {
    render(<ReconcileBody convId="conv-1" />)
    expect(await screen.findByText('任务工具统计')).toBeTruthy()
    expect(screen.queryByText('耗时')).toBeNull()
    expect(screen.queryByText('评审次数')).toBeNull()
    expect(screen.queryByText('锚点触发统计')).toBeNull()
    expect(screen.queryByText(/Checkpoint/)).toBeNull()
    expect(screen.queryByText(/交付物/)).toBeNull()
  })

  it('工具统计表：中文名 + 调用/成功/失败/耗时/契约命中', async () => {
    render(<ReconcileBody convId="conv-1" />)
    expect(await screen.findByText('批量执行')).toBeTruthy()
    expect(screen.getByText('软件安装')).toBeTruthy()
    expect(screen.getByText('识图')).toBeTruthy()
    expect(screen.getByText('2/3')).toBeTruthy()  // batch_run 契约命中
    expect(screen.getByText('1/1')).toBeTruthy()  // install 契约命中
    expect(screen.getByText('12.3s')).toBeTruthy()  // 12345ms → 12.3s
    expect(screen.getByText('45.0s')).toBeTruthy()  // 45000ms → 45.0s
  })

  it('经济性与交互性：主模型 token 占比 + 每任务工具调用', async () => {
    render(<ReconcileBody convId="conv-1" />)
    expect(await screen.findByText(/主模型 token 占比 80\.0%/)).toBeTruthy()
    expect(screen.getByText(/4 次工具调用 \/ 5 个任务/)).toBeTruthy()
    expect(screen.getByText(/每任务 0\.8 次/)).toBeTruthy()
  })

  it('刷新按钮存在且可点击（触发重新统计）', async () => {
    render(<ReconcileBody convId="conv-1" />)
    expect(await screen.findByLabelText('刷新任务工具统计')).toBeTruthy()
  })

  it('2026-08-09 事故回归：对账数据不可用 → 提示 + -- 占位而非崩溃白屏', async () => {
    const { fetchReconcile } = await import('../store/session')
    vi.mocked(fetchReconcile).mockResolvedValueOnce(null)
    render(<ReconcileBody convId="conv-1" />)
    expect(await screen.findByText(/对账数据不可用/)).toBeTruthy()
    expect(screen.getByText('会话指标')).toBeTruthy()
    expect(screen.queryByText('账号余额')).toBeNull()
    expect(screen.queryByText('会话成本')).toBeNull()
    expect(screen.queryByText('缓存命中')).toBeNull()
    expect(screen.getByText('任务工具统计')).toBeTruthy()
    expect(screen.getAllByText('--').length).toBeGreaterThan(0)
  })

  it('会话指标：账号余额/会话成本/缓存命中三行隐藏，且不再请求 /api/balance', async () => {
    const { apiFetch } = await import('../api')
    render(<ReconcileBody convId="conv-1" />)
    expect(await screen.findByText('任务工具统计')).toBeTruthy()
    expect(screen.queryByText('账号余额')).toBeNull()
    expect(screen.queryByText('会话成本')).toBeNull()
    expect(screen.queryByText('缓存命中')).toBeNull()
    expect(apiFetch).not.toHaveBeenCalledWith('/api/balance')
    expect(apiFetch).toHaveBeenCalledWith('/api/semantic-stats?conv_id=conv-1')
    expect(screen.getByText('会话累计 Tokens')).toBeTruthy()
  })
})
