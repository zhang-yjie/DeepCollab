// @vitest-environment jsdom
// 会话指标区块（/api/metrics?format=json）自测：峰值两行渲染 + 失败降级不崩溃
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'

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

const METRICS = {
  max_prompt_tokens: 12345,
  max_completion_tokens: 6789,
  max_rollbacks: 2,
  max_records: [{ ts: 1750000000, prompt_tokens: 12345, completion_tokens: 6789 }],
}

vi.mock('../store/session', () => ({
  fetchReconcile: vi.fn(() => Promise.resolve(STATS)),
}))

vi.mock('../api', () => ({
  apiFetch: vi.fn(),
}))

import { apiFetch } from '../api'
import { ReconcileBody } from '../components/ReconcilePanel'

const resp = (data: unknown) =>
  Promise.resolve({ ok: true, json: () => Promise.resolve(data) } as Response)

beforeEach(() => {
  cleanup()
  vi.mocked(apiFetch).mockImplementation((url: string) => {
    const u = String(url)
    if (u.includes('/api/metrics')) return resp(METRICS)
    return Promise.resolve({ ok: false } as Response)
  })
})

afterEach(() => {
  vi.clearAllMocks()
  cleanup() // 现有定时器/卸载处理方式：卸载触发 useEffect 清理，2s 轮询不泄漏
})

// 取「标签所在 cost-row」内的 c-value 文本，避免与其它 — / 数字混淆
const rowValue = (label: string) =>
  screen.getByText(label).closest('.cost-row')?.querySelector('.c-value')?.textContent

describe('ReconcileBody 会话指标区块（/api/metrics?format=json）', () => {
  it('渲染「单次输入峰值」「单次输出峰值」两行，数值来自 /api/metrics JSON', async () => {
    render(<ReconcileBody convId="c1" />)
    // 两行标签出现（「峰值回滚」展示已按用户决定移除）
    expect(await screen.findByText('单次输入峰值')).toBeTruthy()
    expect(screen.getByText('单次输出峰值')).toBeTruthy()
    // 数值来自 mock 的 /api/metrics JSON（toLocaleString 千分位）
    expect(screen.getByText('12,345')).toBeTruthy()
    expect(screen.getByText('6,789')).toBeTruthy()
    // 行内精确核对：标签行 c-value 与 JSON 字段一一对应
    expect(rowValue('单次输入峰值')).toBe('12,345')
    expect(rowValue('单次输出峰值')).toBe('6,789')
    // 「峰值回滚」行不再渲染
    expect(screen.queryByText('峰值回滚')).toBeNull()
    // 数据源证据：tick 内对 /api/metrics?format=json 的拉取确实发生
    expect(apiFetch).toHaveBeenCalledWith('/api/metrics?format=json')
  })

  it('轮询复用现有 tick（metrics 无独立定时器）；/api/metrics 失败 → 两行显示 — 且组件不崩溃', async () => {
    vi.mocked(apiFetch).mockImplementation((url: string) => {
      const u = String(url)
      if (u.includes('/api/metrics')) return Promise.reject(new Error('metrics down'))
      return Promise.resolve({ ok: false } as Response)
    })
    render(<ReconcileBody convId="c1" />)
    await waitFor(() => {
      expect(apiFetch).toHaveBeenCalledWith('/api/metrics?format=json')
    })
    expect(apiFetch).not.toHaveBeenCalledWith('/api/balance')
    expect(screen.queryByText('账号余额')).toBeNull()
    expect(screen.queryByText('会话成本')).toBeNull()
    expect(screen.queryByText('缓存命中')).toBeNull()
    // 两行显示 — 而非崩溃
    expect(screen.getByText('会话指标')).toBeTruthy()
    expect(rowValue('单次输入峰值')).toBe('—')
    expect(rowValue('单次输出峰值')).toBe('—')
    // 其余区块完好（未白屏）
    expect(screen.getByText('任务工具统计')).toBeTruthy()
  })
})
