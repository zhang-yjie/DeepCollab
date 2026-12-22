import { useCallback, useEffect, useState } from 'react'
import { apiFetch } from '../api'
import { subscribeEvent } from '../hooks/ws-manager'
import { confirmDialog, toast } from '../store/dialog'

export interface MemoryItem {
  id: string
  kind: string
  subject: string
  content: string
  scope: 'project' | 'global'
  status: string
  project_id: string | null
  project_name: string | null
  conversation_id: string | null
  source_type: string
  source_id: string
  confidence: number
  importance: number
  created_at: number
  updated_at: number
}

type Scope = 'project' | 'global'

export function fetchFacts(convId: string): Promise<{ confirmed: MemoryItem[]; pending: MemoryItem[] } | null> {
  return apiFetch(`/api/memory-items?conversation_id=${encodeURIComponent(convId)}`)
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null)
}

const REFRESH_MS = 5000

function Icon({ d, size = 14 }: { d: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={d} />
    </svg>
  )
}

const ICON_PENCIL = 'M11.5 2.5l2 2L5 13l-2.8.8L3 11z'
const ICON_TRASH = 'M2 4h12M6 4V2.5a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1V4M4 4l1 9.5a1 1 0 0 0 1 .9h4a1 1 0 0 0 1-.9L12 4'
const ICON_PLUS = 'M8 3v10M3 8h10'
const ICON_CHECK = 'M3 8.5l3.2 3.2L13 5'
const ICON_X = 'M4 4l8 8M12 4l-8 8'

export function FactsPanel({ convId }: { convId: string }) {
  const [confirmed, setConfirmed] = useState<MemoryItem[]>([])
  const [pending, setPending] = useState<MemoryItem[]>([])
  const [error, setError] = useState('')
  const [pendingScope, setPendingScope] = useState<Record<string, Scope>>({})
  const [editId, setEditId] = useState<string | null>(null)
  const [editDraft, setEditDraft] = useState<{ subject: string; content: string; scope: Scope }>({ subject: '', content: '', scope: 'project' })
  const [addOpen, setAddOpen] = useState(false)
  const [addDraft, setAddDraft] = useState<{ subject: string; content: string; scope: Scope }>({ subject: '', content: '', scope: 'project' })
  const [busy, setBusy] = useState(false)

  const reload = useCallback(async () => {
    if (!convId) {
      setError('无活动会话')
      return
    }
    const data = await fetchFacts(convId)
    if (!data) {
      setError('事实数据不可用（会话不存在或后端未初始化）')
      return
    }
    setConfirmed(data.confirmed ?? [])
    setPending(data.pending ?? [])
    setError('')
  }, [convId])

  useEffect(() => {
    if (!convId) return
    void reload()
    const timer = setInterval(reload, REFRESH_MS)
    return () => clearInterval(timer)
  }, [convId, reload])

  useEffect(() => {
    return subscribeEvent('fact_candidates', () => {
      void reload()
    }, true)
  }, [reload])

  const call = useCallback(async (path: string, init?: RequestInit) => {
    setBusy(true)
    try {
      const r = await apiFetch(path, init)
      const data = (await r.json().catch(() => ({}))) as { ok?: boolean; error?: string }
      if (!r.ok || data.ok === false) {
        toast(data.error || '操作失败', 'error')
        return false
      }
      await reload()
      return true
    } catch {
      toast('网络请求失败', 'error')
      return false
    } finally {
      setBusy(false)
    }
  }, [reload])

  const addFact = async () => {
    if (!addDraft.content.trim()) {
      toast('事实内容不能为空', 'error')
      return
    }
    const ok = await call('/api/memory-items', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: convId, subject: addDraft.subject, content: addDraft.content, scope: addDraft.scope }),
    })
    if (ok) {
      setAddOpen(false)
      setAddDraft({ subject: '', content: '', scope: 'project' })
      toast('已新增事实', 'success')
    }
  }

  const saveEdit = async () => {
    if (!editId) return
    if (!editDraft.content.trim()) {
      toast('事实内容不能为空', 'error')
      return
    }
    const ok = await call(`/api/memory-items/${encodeURIComponent(editId)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: convId, subject: editDraft.subject, content: editDraft.content, scope: editDraft.scope }),
    })
    if (ok) {
      setEditId(null)
      toast('已保存修改', 'success')
    }
  }

  const delFact = async (item: MemoryItem) => {
    const ok = await confirmDialog({ title: '删除事实', message: `确定删除「${item.subject || item.content.slice(0, 30)}」吗？删除后不再注入上下文。`, danger: true, okText: '删除', cancelText: '取消' })
    if (!ok) return
    const done = await call(`/api/memory-items/${encodeURIComponent(item.id)}`, { method: 'DELETE' })
    if (done) toast('已删除', 'success')
  }

  const confirmItem = async (item: MemoryItem) => {
    await call(`/api/memory-items/${encodeURIComponent(item.id)}/confirm`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: convId, scope: pendingScope[item.id] ?? item.scope }),
    })
  }

  const rejectItem = async (item: MemoryItem) => {
    const ok = await confirmDialog({ title: '取消候选', message: `确定取消「${item.content.slice(0, 40)}」吗？该候选将不再显示。`, okText: '取消', cancelText: '返回' })
    if (!ok) return
    await call(`/api/memory-items/${encodeURIComponent(item.id)}/reject`, { method: 'POST' })
  }

  const clearPending = async () => {
    if (pending.length === 0) return
    const ok = await confirmDialog({ title: '清空全部待确认', message: `确定清空全部 ${pending.length} 条待确认事实吗？清空后这些候选不再显示。`, danger: true, okText: '清空', cancelText: '取消' })
    if (!ok) return
    const done = await call('/api/memory-items/reject-all', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: convId }),
    })
    if (done) toast('已清空全部待确认候选', 'success')
  }

  const changeScope = async (item: MemoryItem, scope: Scope) => {
    const ok = await call(`/api/memory-items/${encodeURIComponent(item.id)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: convId, scope }),
    })
    if (ok) toast(scope === 'global' ? '已切换为全局事实' : '已切换为项目事实', 'success')
  }

  return (
    <div className="rc-body facts-body">
      {error && <p className="s-err">{error}</p>}
      <div className="fp-section">
        <div className="fp-title-row">
          <div className="panel-title">已确认事实</div>
          <button
            className="ft-icon-btn ft-add-btn"
            onClick={() => {
              setAddOpen(!addOpen)
              setEditId(null)
            }}
            title="新增事实"
            aria-label="新增事实"
            disabled={busy}
          >
            <Icon d={ICON_PLUS} />
          </button>
        </div>
        {addOpen && (
          <div className="ft-form">
            <input
              className="ft-input"
              placeholder="标题（可选）"
              value={addDraft.subject}
              maxLength={120}
              onChange={(e) => setAddDraft({ ...addDraft, subject: e.target.value })}
            />
            <textarea
              className="ft-input ft-textarea"
              placeholder="事实内容"
              value={addDraft.content}
              maxLength={2000}
              rows={10}
              onChange={(e) => setAddDraft({ ...addDraft, content: e.target.value })}
            />
            <div className="ft-form-row">
              <select
                className="ft-select"
                value={addDraft.scope}
                aria-label="新增事实作用域"
                onChange={(e) => setAddDraft({ ...addDraft, scope: e.target.value as Scope })}
              >
                <option value="global">全局</option>
                <option value="project">项目</option>
              </select>
              <button className="ft-mini-btn primary" onClick={addFact} disabled={busy}>添加</button>
              <button className="ft-mini-btn" onClick={() => setAddOpen(false)} disabled={busy}>取消</button>
            </div>
          </div>
        )}
        {confirmed.length === 0 ? (
          <p className="d-dim">暂无已确认事实（可在压缩后确认候选，或手动新增）</p>
        ) : (
          confirmed.map((item) => {
            const editing = editId === item.id
            return (
              <div key={item.id} className="ft-item">
                {editing ? (
                  <select
                    className={`ft-select ft-tag-select ${editDraft.scope}`}
                    value={editDraft.scope}
                    aria-label="编辑作用域"
                    title="全局事实（跨项目共享）/ 项目事实"
                    onChange={(e) => setEditDraft({ ...editDraft, scope: e.target.value as Scope })}
                  >
                    <option value="global">全局</option>
                    <option value="project">项目</option>
                  </select>
                ) : (
                  <select
                    className={`ft-select ft-tag-select ${item.scope}`}
                    value={item.scope}
                    aria-label="事实作用域"
                    title="点击修改：全局（跨项目共享）/ 项目"
                    onChange={(e) => changeScope(item, e.target.value as Scope)}
                    disabled={busy}
                  >
                    <option value="global">全局</option>
                    <option value="project">项目</option>
                  </select>
                )}
                <div className="ft-item-main">
                  {editing ? (
                    <>
                      <input
                        className="ft-input"
                        value={editDraft.subject}
                        maxLength={120}
                        aria-label="编辑标题"
                        onChange={(e) => setEditDraft({ ...editDraft, subject: e.target.value })}
                      />
                      <textarea
                        className="ft-input ft-textarea"
                        value={editDraft.content}
                        maxLength={2000}
                        rows={10}
                        aria-label="编辑内容"
                        onChange={(e) => setEditDraft({ ...editDraft, content: e.target.value })}
                      />
                    </>
                  ) : (
                    <>
                      <span className="ft-subject">{item.subject || item.content.slice(0, 40)}</span>
                      <span className="ft-content">{item.content}</span>
                    </>
                  )}
                </div>
                <div className="ft-actions">
                  {editing ? (
                    <>
                      <button className="ft-icon-btn" onClick={saveEdit} disabled={busy} title="保存" aria-label="保存修改">
                        <Icon d={ICON_CHECK} />
                      </button>
                      <button className="ft-icon-btn x" onClick={() => setEditId(null)} disabled={busy} title="取消编辑" aria-label="取消编辑">
                        <Icon d={ICON_X} />
                      </button>
                    </>
                  ) : (
                    <>
                      <button
                        className="ft-icon-btn edit"
                        onClick={() => {
                          setEditId(item.id)
                          setEditDraft({ subject: item.subject, content: item.content, scope: item.scope })
                          setAddOpen(false)
                        }}
                        disabled={busy}
                        title="编辑"
                        aria-label="编辑事实"
                      >
                        <Icon d={ICON_PENCIL} />
                      </button>
                      <button className="ft-icon-btn del" onClick={() => delFact(item)} disabled={busy} title="删除" aria-label="删除事实">
                        <Icon d={ICON_TRASH} />
                      </button>
                    </>
                  )}
                </div>
              </div>
            )
          })
        )}
      </div>

      <div className="fp-section">
        <div className="fp-title-row">
          <div className="panel-title">待确认{pending.length > 0 ? ` ${pending.length}` : ''}</div>
          {pending.length > 0 && (
            <button
              className="ft-icon-btn danger"
              onClick={clearPending}
              disabled={busy}
              title="清空全部待确认"
              aria-label="清空全部待确认"
            >
              <Icon d={ICON_TRASH} />
            </button>
          )}
        </div>
        {pending.length === 0 ? (
          <p className="d-dim">暂无待确认事实（上下文压缩时会自动提取候选，可在此确认或取消）</p>
        ) : (
          pending.map((item) => (
            <div key={item.id} className="ft-item pending">
              <div className="ft-item-main">
                <span className="ft-subject">{item.subject || item.content.slice(0, 40)}</span>
                <span className="ft-content">{item.content}</span>
              </div>
              <div className="ft-actions">
                <select
                  className="ft-select"
                  value={pendingScope[item.id] ?? item.scope}
                  aria-label="候选作用域"
                  title="修改标签：全局/项目"
                  onChange={(e) => setPendingScope({ ...pendingScope, [item.id]: e.target.value as Scope })}
                >
                  <option value="global">全局</option>
                  <option value="project">项目</option>
                </select>
                <button className="ft-icon-btn ok" onClick={() => confirmItem(item)} disabled={busy} title="确认入库" aria-label="确认候选">
                  <Icon d={ICON_CHECK} />
                </button>
                <button className="ft-icon-btn danger" onClick={() => rejectItem(item)} disabled={busy} title="取消候选" aria-label="取消候选">
                  <Icon d={ICON_X} />
                </button>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  )
}
