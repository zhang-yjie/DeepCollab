                                            
                                                                    
                                                                            
                                                             
import { useEffect, useState } from 'react'
import { apiFetch } from '../api'
import { ROLE_COLOR, ROLE_LABEL } from '../store/subtasks'
import { stripToolPrefix } from '../lib/toolName'

                                                                 

export interface LlmUsage {
  prompt_tokens?: number
  completion_tokens?: number
  total_tokens?: number
  [k: string]: unknown
}

export interface LlmMessageItem {
  role: string
  content: string
}

export interface LlmToolCall {
  name?: string
  arguments?: string
  [k: string]: unknown
}

                                                                                
export interface LlmTurn {
  request_id: string
  model?: string
  role?: string
  task_id?: string | null
  messages?: LlmMessageItem[]
  messages_meta?: { count?: number; est_tokens?: number }
  response_text?: string
  reasoning?: string
  tool_calls?: LlmToolCall[]
  usage?: LlmUsage | null
  elapsed_ms?: number
  error?: string | null
}

export interface LlmExchangeResponse {
  conv_id: string
  turns: LlmTurn[]
  error?: string
}

export function fetchLlmExchange(convId: string, detail: 0 | 1, tail = 200): Promise<LlmExchangeResponse | null> {
  return apiFetch(`/api/replay?conv_id=${encodeURIComponent(convId)}&tail=${tail}&detail=${detail}`)
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null)
}

                                                                  

const fmtSec = (ms: number | undefined) => (ms === undefined ? '' : `${(ms / 1000).toFixed(1)}s`)
const fmtTokens = (u: LlmUsage | null | undefined) =>
  u?.total_tokens != null ? `${u.total_tokens.toLocaleString()} tok` : ''

function roleTag(role: string | undefined): { label: string; color: string } {
  const r = role ?? ''
  const key = (Object.keys(ROLE_LABEL) as (keyof typeof ROLE_LABEL)[]).find((k) => k === r)
  return { label: key ? ROLE_LABEL[key] : r || 'llm', color: key ? ROLE_COLOR[key] : '#9ca3af' }
}

                                                                    

export function LlmExchangeView({ convId }: { convId: string }) {
  const [turns, setTurns] = useState<LlmTurn[]>([])
  const [detail, setDetail] = useState<LlmTurn[] | null>(null)                 
  const [openId, setOpenId] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

                                                         
  useEffect(() => {
    if (!convId) {
      setError('无活动会话')
      return
    }
    let cancelled = false
    const tick = () => {
      fetchLlmExchange(convId, 0).then((d) => {
        if (cancelled) return
        setLoading(false)
        if (d?.error) setError(d.error)
        else if (d) setTurns((d.turns ?? []).filter((t) => t.request_id))
        else setError('LLM 交互记录不可用（trace 未开启或后端未初始化）')
      })
    }
    setLoading(true)
    tick()
    const timer = setInterval(tick, 2000)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [convId])

                                           
  const openTurn = (rid: string) => {
    setOpenId(rid)
    if (detail) return
    if (!convId) return
    fetchLlmExchange(convId, 1).then((d) => {
      if (d?.turns) setDetail(d.turns)
    })
  }

  const open = detail ? detail.find((t) => t.request_id === openId) : null
  const meta = turns.find((t) => t.request_id === openId)

  if (!convId) return null

  return (
    <div className="fp-section" data-testid="llm-exchange">
      <div className="fp-title">LLM 交互（输入 / 输出）</div>
      {error && <p className="s-err">{error}</p>}
      {loading && <p className="d-dim">加载中…</p>}
      {!loading && !error && turns.length === 0 && (
        <p className="d-dim">当前会话暂无 LLM 交互记录（trace_enabled 未开启或会话无 LLM 活动）</p>
      )}
      {turns.length > 0 && (
        <ul className="rc-list trace-list">
          {turns.map((t) => {
            const tag = roleTag(t.role)
            const isOpen = t.request_id === openId
            return (
              <li key={t.request_id}>
                <button
                  className={`lx-row${isOpen ? ' open' : ''}`}
                  onClick={() => (isOpen ? setOpenId(null) : openTurn(t.request_id))}
                  title={t.error ? `调用失败：${t.error}` : '点击查看完整输入/输出'}
                >
                  <span className="lx-role" style={{ color: tag.color, borderColor: tag.color }}>{tag.label}</span>
                  <span className="lx-model">{t.model || '默认模型'}</span>
                  <span className="lx-meta">
                    {t.error ? '✗ 失败' : `${fmtSec(t.elapsed_ms)}${fmtTokens(t.usage) ? ' · ' + fmtTokens(t.usage) : ''}`}
                  </span>
                  <span className="lx-caret">{isOpen ? '▾' : '▸'}</span>
                </button>
                {isOpen && (
                  <div className="lx-body">
                    {                               }
                    <div className="d-section">输入 messages</div>
                    {open?.messages && open.messages.length > 0 ? (
                      <div className="lx-msgs">
                        {open.messages.map((m, i) => (
                          <div key={i} className={`lx-msg lx-msg-${m.role}`}>
                            <span className="lx-msg-role">{m.role}</span>
                            <pre className="d-content">{m.content || '（空）'}</pre>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="d-dim">
                        {meta?.messages_meta?.count != null ? `共 ${meta.messages_meta.count} 条（加载完整内容后逐条展示）` : '（无输入记录）'}
                      </p>
                    )}
                    {        }
                    <div className="d-section">输出</div>
                    {open?.response_text ? (
                      <pre className="d-content">{open.response_text}</pre>
                    ) : (
                      <p className="d-dim">（无文本输出）</p>
                    )}
                    {                                }
                    {open?.reasoning ? (
                      <>
                        <div className="d-section">思维链</div>
                        <pre className="d-content">{open.reasoning}</pre>
                      </>
                    ) : null}
                    {          }
                    {open?.tool_calls && open.tool_calls.length > 0 && (
                      <>
                        <div className="d-section">工具调用</div>
                        {open.tool_calls.map((tc, i) => (
                          <div key={i} className="d-tool">
                            <span className="d-tool-name">{tc.name ? stripToolPrefix(tc.name) : '(unnamed)'}</span>
                          </div>
                        ))}
                      </>
                    )}
                    {           }
                    <p className="d-dim lx-foot">
                      {open?.model ? `模型 ${open.model}` : ''}
                      {open?.elapsed_ms != null ? ` · 耗时 ${fmtSec(open.elapsed_ms)}` : ''}
                      {fmtTokens(open?.usage) ? ` · ${fmtTokens(open?.usage)}` : ''}
                      {open?.usage?.prompt_tokens != null ? `（入 ${open.usage.prompt_tokens} / 出 ${open.usage.completion_tokens ?? 0}）` : ''}
                      {open?.error ? ` · ✗ ${open.error}` : ''}
                    </p>
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
