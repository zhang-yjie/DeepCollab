// @vitest-environment jsdom
                                                                               
                                                              
                                                               
import { afterEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from '../api'
import { fetchReconcile } from '../store/session'

vi.mock('../api', () => ({
  apiFetch: vi.fn(),
}))

const ok = (body: unknown) => Promise.resolve({ ok: true, json: () => Promise.resolve(body) } as Response)
const notFound = () => Promise.resolve({ ok: false, status: 404 } as Response)

afterEach(() => {
  vi.clearAllMocks()
})

describe('fetchReconcile（error 响应识别）', () => {
  it('200 + {error:...} → 返回 null（不再当 stats 使用）', async () => {
    vi.mocked(apiFetch).mockReturnValue(ok({ error: '会话不存在' }) as never)
    const s = await fetchReconcile('conv-1')
    expect(s).toBeNull()
    expect(apiFetch).toHaveBeenCalledWith('/api/stats?conv_id=conv-1')
  })

  it('404 → 返回 null', async () => {
    vi.mocked(apiFetch).mockReturnValue(notFound() as never)
    expect(await fetchReconcile('conv-1')).toBeNull()
  })

  it('200 + 正常结构 → 原样返回', async () => {
    const stats = {
      mode: 'solo',
      gate: '',
      review: { plan_review_verdicts: [], deliver_review_verdicts: [], review_counter: {} },
      anchor_stats: {},
      checkpoint: {},
      cost_total: 0.1,
      cost_budget: null,
      tokens_total: 5,
      deliverables: [],
      test_results: [],
      stage_progress: [],
    }
    vi.mocked(apiFetch).mockReturnValue(ok(stats) as never)
    expect(await fetchReconcile('conv-1')).toEqual(stats)
  })

  it('网络异常 → 返回 null（不抛）', async () => {
    vi.mocked(apiFetch).mockRejectedValue(new Error('network down') as never)
    expect(await fetchReconcile('conv-1')).toBeNull()
  })
})
