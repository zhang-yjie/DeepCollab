                                                                  
import { useEffect, useRef, useState } from 'react'
import { formatDuration, ROLE_COLOR, SUBTASK_STATUS_META, subtasksStore, type SubtaskItem } from '../store/subtasks'
import { useStore } from '../store/createStore'
import { useRoleNames } from '../store/session'
import { sanitizeToolLeak } from '../lib/sanitizeToolLeak'
import { stripThinkingBlocks } from '../lib/sanitizeThinking'

function cleanSubtaskText(text: string) {
  return stripThinkingBlocks(sanitizeToolLeak(text))
}

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [active])
  return now
}

function progressOf(st: SubtaskItem, now: number): { text: string; nowText: string; pct: number | null } {
  const p = st.lastProgress
  const elapsed = p ? Math.max(0, (p.elapsed_s ?? 0) + (now - p.ts) / 1000) : Math.max(0, (now - st.ts) / 1000)
  const budget = p?.budget_s ?? 0
  const iter = p?.iteration ?? 0
  const parts = [`已运行 ${formatDuration(elapsed)}`]
  if (budget > 0) parts.push(`预算 ${formatDuration(budget)}`)
  if (iter > 0) parts.push(`第 ${iter} 轮`)
  let nowText = '模型生成中'
  if (st.currentTool) {
    const cur = st.currentStartedAt ? Math.max(0, (now - st.currentStartedAt) / 1000) : 0
    const argPart = st.currentArgs ? ` ${st.currentArgs}` : ''
    nowText = `正在执行 ${st.currentTool}${argPart}${cur >= 1 ? `（${formatDuration(cur)}）` : ''}`
  }
  return {
    text: parts.join(' · '),
    nowText,
    pct: budget > 0 ? Math.min(100, Math.round((elapsed / budget) * 100)) : null,
  }
}

export function SubtaskCard({ st, onOpen }: { st: SubtaskItem; onOpen: (st: SubtaskItem) => void }) {
  const meta = SUBTASK_STATUS_META[st.status]
  const color = ROLE_COLOR[st.role]
  const roleNames = useRoleNames()
  const now = useNow(st.status === 'running')
  const prog = progressOf(st, now)
  return (
    <div className="subtask" onClick={() => onOpen(st)}>
      <div className="s-head">
        <span className="s-role" style={{ color, borderColor: color }}>{roleNames[st.role] ?? st.role}</span>
        <span className="s-title">{st.title || st.taskId}</span>
        <span className={`stat-badge ${meta.cls}`}>
          {meta.label}
          {st.status === 'running' ? '…' : st.status === 'success' ? ' ✓' : ['failed', 'timeout', 'error'].includes(st.status) ? ' ✗' : ''}
        </span>
      </div>
      {st.resultSummary && <div className="s-sum">{cleanSubtaskText(st.resultSummary)}</div>}
      {st.error && <div className="s-err">{cleanSubtaskText(st.error)}</div>}
      <div className="tool-line">
        {st.toolEvents.length > 0
          ? st.toolEvents.map((t) => `${t.name} ${t.status === 'done' ? '✓' : t.status === 'error' ? '✗' : '…'}`).join('  ')
          : '等待工具调用…'}
      </div>
      {st.status === 'running' && (
        <div className="s-prog">
          <span className="s-prog-time">{prog.text}</span>
          <span className="s-prog-now">{prog.nowText}</span>
        </div>
      )}
    </div>
  )
}

export function SubtaskDrawer({ task, onClose }: { task: SubtaskItem; onClose: () => void }) {
  const taskProp = task
  const live = useStore(subtasksStore, (s) => s.byId[taskProp.taskId] ?? taskProp)
  const roleNames = useRoleNames()
  const now = useNow(live.status === 'running')
  const prog = progressOf(live, now)
  const thinkRef = useRef<HTMLPreElement>(null)
  const stickRef = useRef(true)
  const thinking = live.thinking ?? ''
  useEffect(() => {
    const el = thinkRef.current
    if (!el || !stickRef.current) return
    el.scrollTop = el.scrollHeight
  }, [thinking])
  return (
    <div className="drawer-backdrop open" onClick={onClose}>
      <div className="drawer" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-head">
          <b>{roleNames[live.role] ?? live.role} 子任务</b>
          <button onClick={onClose}>关闭</button>
        </div>
        <div className="drawer-body">
          <div className="d-meta">
          <p className="d-title">{live.title}</p>
          {live.resultSummary && <p className="d-sum">{cleanSubtaskText(live.resultSummary)}</p>}
          {live.error && <p className="s-err">{cleanSubtaskText(live.error)}</p>}
          {live.usage && (
            <p className="d-usage">
              用量：{live.usage.total_tokens ?? 0} tokens
              （输入 {live.usage.prompt_tokens ?? 0} / 输出 {live.usage.completion_tokens ?? 0}）
            </p>
          )}
          {live.status === 'running' ? (
            <div className="d-prog">
              {prog.pct != null && (
                <div className="d-prog-bar">
                  <div className="d-prog-fill" style={{ width: `${prog.pct}%` }} />
                </div>
              )}
              <div className="d-prog-txt">{prog.text}{prog.pct != null ? ` · 预算已用 ${prog.pct}%` : ''}</div>
              <div className="d-prog-now">{prog.nowText}</div>
            </div>
          ) : (
            live.durationMs != null && (
              <p className="d-usage">耗时：{formatDuration(live.durationMs / 1000)}</p>
            )
          )}
          </div>
          <div className="d-split">
            <div className="d-pane">
              <div className="d-section">思考过程</div>
              <pre
                className="d-think"
                ref={thinkRef}
                onScroll={(e) => {
                  const el = e.currentTarget
                  stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
                }}
              >
                {thinking.trim()
                  ? thinking
                  : live.status === 'running' ? '（模型思考中…）' : '（本次子任务无思考输出）'}
              </pre>
            </div>
            <div className="d-pane">
              <div className="d-scroll">
          <div className="d-section">工具调用</div>
          {live.toolEvents.length === 0 ? (
            <p className="d-dim">（无）</p>
          ) : (
            live.toolEvents.map((t, i) => (
              <div key={i} className={`d-tool d-tool-${t.status}`}>
                <span className="d-tool-name">{t.name}</span>
                <span className="d-tool-status">
                  {t.status === 'done' ? '✓' : t.status === 'error' ? '✗' : '…'}
                </span>
                {t.message && <span className="d-tool-msg">{t.message}</span>}
              </div>
            ))
          )}
          {live.content && (
            <>
              <div className="d-section">输出流</div>
              <pre className="d-content">{cleanSubtaskText(live.content)}</pre>
            </>
          )}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
