                                                                    
                                                 
                                       
                                                                              
import { useCallback, useEffect, useState } from 'react'
import { apiFetch } from '../api'
import { fetchReconcile, type ReconcileStats } from '../store/session'
import { LlmExchangeView } from './LlmExchange'
import { stripToolPrefix } from '../lib/toolName'

                                        
export interface SemanticToolStat {
  name: string
  calls: number
  success: number
  failed: number
  avg_duration_ms: number | null
  contract_ok: number
  contract_total: number
}
export interface SemanticStats {
  conv_id?: string
  tools: SemanticToolStat[]
  economy?: {
    cost_by_role: Record<string, number>
    tokens_by_role: Record<string, number>
    cost_total: number
    tokens_total: number
    main_token_ratio: number | null
  }
  interaction?: { turns: number; tool_calls_total: number; calls_per_turn: number | null }
  error?: string
}

export interface MetricsSnapshot {
  max_prompt_tokens: number
  max_completion_tokens: number
  max_rollbacks: number
  max_records: { ts: number; prompt_tokens: number; completion_tokens: number }[]
}

export function fetchSemanticStats(convId: string): Promise<SemanticStats | null> {
  return apiFetch(`/api/semantic-stats?conv_id=${encodeURIComponent(convId)}`)
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null)
}

const TOOL_LABELS: Record<string, string> = {
  batch_run: '批量执行',
  read_large_file: '大文件阅读',
  batch_fetch: '批量抓取',
  install_package: '软件安装',
  download_file: '文件下载',
  vision_analyze: '识图',
  plan_review: '计划评审',
  deliverable_audit: '交付验收',
}

                                                  
const REFRESH_MS = 2000

export function ReconcileBody({ convId }: { convId: string }) {
  const [stats, setStats] = useState<ReconcileStats | null>(null)
  const [semantic, setSemantic] = useState<SemanticStats | null>(null)
                                                  
  const [llmCalls, setLlmCalls] = useState<number | null>(null)
  const [metrics, setMetrics] = useState<MetricsSnapshot | null>(null)
  const [error, setError] = useState('')

  const tick = useCallback(async (cancelled: () => boolean) => {
                        
    const [s, sm, t, m] = await Promise.all([
      fetchReconcile(convId),
      fetchSemanticStats(convId),
      apiFetch(`/api/trace?conv_id=${encodeURIComponent(convId)}&tail=0`)
        .then((r) => (r.ok ? r.json() : null))
        .catch(() => null),
      apiFetch('/api/metrics?format=json')
        .then((r) => (r.ok ? r.json() : null))
        .catch(() => null),
    ])
    if (cancelled()) return
    if (s) {
      setStats(s)
      setError('')
    } else {
                                       
      setError((prev) => prev || '对账数据不可用（会话不存在或后端未初始化）')
    }
    if (sm && !sm.error) setSemantic(sm)
    const lc = (t as { summary?: { llm_calls?: number } } | null)?.summary?.llm_calls
    if (lc != null) setLlmCalls(Number(lc))
    if (m) setMetrics(m as MetricsSnapshot)
  }, [convId])

  useEffect(() => {
    if (!convId) {
      setError('无活动会话')
      return
    }
    let cancelled = false
    tick(() => cancelled)
    const timer = setInterval(() => tick(() => cancelled), REFRESH_MS)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [convId, tick])

                                   
  const [refreshing, setRefreshing] = useState(false)
  const onRefresh = async () => {
    if (!convId || refreshing) return
    setRefreshing(true)
    try {
      let cancelled = false
      await tick(() => cancelled)
      const sm = await fetchSemanticStats(convId)
      if (sm && !sm.error) setSemantic(sm)
    } finally {
      setRefreshing(false)
    }
  }

                                                            
                             
                                                        
  const loaded = !!stats
  const tokensTotal = Number(stats?.tokens_total ?? 0)
  const semTools = semantic?.tools ?? []
  const economy = semantic?.economy
  const interaction = semantic?.interaction

  const fmtSec = (ms: number | null | undefined) => (ms == null ? '—' : `${(ms / 1000).toFixed(1)}s`)
  const fmtRatio = (r: number | null | undefined) => (r == null ? '—' : `${(r * 100).toFixed(1)}%`)
  const lastPeak = metrics?.max_records?.length ? metrics.max_records[metrics.max_records.length - 1] : null
  const peakTip = lastPeak
    ? `进程级统计（主模型与子任务均计入）；最近峰值时间 ${new Date(lastPeak.ts * 1000).toLocaleString()}`
    : '进程级统计（主模型与子任务均计入）'

  return (
    <div className="rc-body">
      {error && <p className="s-err">{error}</p>}
      {                                                                }
              <div className="fp-section">
                <div className="panel-title">会话指标</div>
                <div className="cost-meter">
                  <div className="cost-row">
                    <span className="c-label">请求数</span>
                    <span className="c-value">{llmCalls != null ? llmCalls.toLocaleString() : '—'}</span>
                  </div>
                  <div className="cost-row">
                    <span className="c-label">会话累计 Tokens</span>
                    <span className="c-value">{loaded ? tokensTotal.toLocaleString() : '--'}</span>
                  </div>
                  <div className="cost-row">
                    <span className="c-label">单次输入峰值</span>
                    <span className="c-value" title={peakTip}>
                      {metrics ? metrics.max_prompt_tokens.toLocaleString() : '—'}
                    </span>
                  </div>
                  <div className="cost-row">
                    <span className="c-label">单次输出峰值</span>
                    <span className="c-value" title={peakTip}>
                      {metrics ? metrics.max_completion_tokens.toLocaleString() : '—'}
                    </span>
                  </div>
                </div>
              </div>

              {                                             }
              <div className="fp-section">
                <div className="fp-title-row">
                  <div className="panel-title">任务工具统计</div>
                  <button
                    className="rc-refresh"
                    onClick={onRefresh}
                    disabled={refreshing || !convId}
                    title="点击立即统计一次（数据源：/api/semantic-stats）"
                    aria-label="刷新任务工具统计"
                  >
                    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9M13.5 2.5v3h-3" />
                    </svg>
                  </button>
                </div>
                {semantic == null ? (
                  <p className="d-dim">--</p>
                ) : (
                  <>
                    <table className="rc-tool-table">
                      <thead>
                        <tr>
                          <th>工具</th><th>调用</th><th>成功</th><th>失败</th><th>平均耗时</th><th>契约命中</th>
                        </tr>
                      </thead>
                      <tbody>
                        {semTools.map((t) => (
                          <tr key={t.name}>
                            <td>{TOOL_LABELS[stripToolPrefix(t.name)] ?? stripToolPrefix(t.name)}</td>
                            <td>{t.calls}</td>
                            <td>{t.success}</td>
                            <td>{t.failed}</td>
                            <td>{fmtSec(t.avg_duration_ms)}</td>
                            <td>{t.contract_total > 0 ? `${t.contract_ok}/${t.contract_total}` : '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    <p className="d-dim">
                      经济性：主模型 token 占比 {fmtRatio(economy?.main_token_ratio)}
                      （主 {(economy?.tokens_by_role?.main ?? 0).toLocaleString()} / 总 {(economy?.tokens_total ?? 0).toLocaleString()}）
                    </p>
                    <p className="d-dim">
                      交互性：{interaction?.tool_calls_total ?? 0} 次工具调用 / {interaction?.turns ?? 0} 个任务
                      {interaction?.calls_per_turn != null ? `（每任务 ${interaction.calls_per_turn} 次）` : ''}
                    </p>
                  </>
                )}
              </div>

              {                                                             }
              <LlmExchangeView convId={convId} />
    </div>
  )
}
