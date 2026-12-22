import { useEffect, useState } from 'react'
import { apiFetch } from '../api'
import { fetchCollabStatus, useCollabConvState } from '../store/collab'
import type { CollabWorkPackageSnapshot } from '../types'

const WP_STATUS_META: Record<string, { label: string; cls: string }> = {
  DRAFT: { label: '草稿', cls: 'cwp-draft' },
  READY: { label: '就绪', cls: 'cwp-ready' },
  RUNNING: { label: '实施中', cls: 'cwp-running' },
  COMPLETED_UNVERIFIED: { label: '待评审', cls: 'cwp-verify' },
  REVIEWING: { label: '评审中', cls: 'cwp-verify' },
  VERIFIED: { label: '已验证', cls: 'cwp-ok' },
  REVISION_REQUIRED: { label: '需返工', cls: 'cwp-rework' },
  FAILED: { label: '失败', cls: 'cwp-fail' },
  CANCELLED: { label: '已取消', cls: 'cwp-cancel' },
}

const STUCK_AFTER_MS = 600_000

interface SkillFlowStage {
  id: string
  title: string
  current: boolean
  done: boolean
}

interface SkillFlowStatus {
  active: boolean
  name?: string
  error?: string
  stages?: SkillFlowStage[]
}

function SkillFlowCard({ flow }: { flow: SkillFlowStatus }) {
  const stages = flow.stages ?? []
  const [collapsed, setCollapsed] = useState(stages.length > 0 && stages.every((s) => s.done))
  const doneCount = stages.filter((s) => s.done).length
  const allDone = stages.length > 0 && doneCount === stages.length
  useEffect(() => {
    if (stages.length === 0) return
    setCollapsed(allDone)
  }, [allDone, stages.length])
  if (stages.length === 0) return null
  const pct = Math.round((doneCount / stages.length) * 100)
  return (
    <div className={`fp-section plan-todo skill-flow${allDone ? ' all-done' : ''}`} data-testid="skill-flow">
      <button
        className="plan-todo-toggle"
        onClick={() => setCollapsed((c) => !c)}
        aria-expanded={!collapsed}
        aria-label={allDone ? '工作流已全部完成，点击展开/收起' : '工作流进度'}
      >
        <span className="plan-todo-title">
          {allDone ? '工作流 · 已全部完成' : '工作流进度'}
          <span className="plan-todo-count">{doneCount}/{stages.length}</span>
        </span>
        <span className="plan-todo-chevron" aria-hidden="true">{collapsed ? '▸' : '▾'}</span>
      </button>
      {!collapsed && (
        <>
          <div className="plan-todo-bar" aria-hidden="true">
            <div className="plan-todo-fill" style={{ width: `${pct}%` }} />
          </div>
          <ul className="plan-todo-list">
            {stages.map((s, i) => (
              <li key={s.id} className={`plan-todo-item${s.done ? ' done' : ''}`} data-testid={`skill-stage-${s.id}`}>
                <span className="plan-todo-check" aria-hidden="true">{s.done ? '✓' : s.current ? '…' : '·'}</span>
                <span className="plan-todo-step">{i + 1}. {s.title}</span>
                {!s.done && s.current && <span className="plan-todo-status">进行中</span>}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  )
}

function fmtDuration(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000))
  const m = Math.floor(s / 60)
  const h = Math.floor(m / 60)
  if (h > 0) return `${h}:${String(m % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
  return `${m}:${String(s % 60).padStart(2, '0')}`
}

function wpStatus(wp: CollabWorkPackageSnapshot) {
  const meta = WP_STATUS_META[wp.status] ?? { label: wp.status, cls: 'cwp-draft' }
  return <span className={`cwp-badge ${meta.cls}`}>{meta.label}</span>
}

function WpRow({ wp }: { wp: CollabWorkPackageSnapshot }) {
  return (
    <div className="cwp-row" data-testid={`wp-${wp.work_package_id}`}>
      <div className="cwp-title-line">
        <span className="cwp-title">{wp.title || wp.work_package_id}</span>
        {wpStatus(wp)}
      </div>
      <div className="cwp-meta">
        角色 {wp.assigned_role || '未分配'} · 尝试 {wp.attempt_count}
        {wp.change_records.length > 0 && <> · 变更 {wp.change_records.length} 步</>}
      </div>
      {wp.change_records.length > 0 && (
        <div className="cwp-changes" data-testid={`wp-changes-${wp.work_package_id}`}>
          {wp.change_records.map((c, i) => (
            <div key={i} className="cwp-change-line">
              {c.op_type} → {c.target_path}
              {c.validation_result ? ` [${c.validation_result}]` : ''}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function CurrentActionCard({ convId }: { convId: string }) {
  const state = useCollabConvState(convId)
  const ca = state.snapshot?.current_action
  if (!ca || !ca.action) return null
  const started = ca.started_at ? Date.now() - ca.started_at * 1000 : 0
  const lastAct = ca.last_activity_at ? Date.now() - ca.last_activity_at * 1000 : 0
  const stuck = lastAct > STUCK_AFTER_MS
  return (
    <div className="collab-current-action" data-testid="collab-current-action">
      <div className="collab-action-line">
        <span className="collab-action-name">
          当前动作：{ca.action}
          {ca.wp_id ? ` · ${ca.wp_id}` : ''}
          {ca.role ? ` · ${ca.role}` : ''}
        </span>
        {stuck && <span className="collab-stuck" data-testid="collab-stuck">疑似卡住（{fmtDuration(lastAct)} 无活动）</span>}
      </div>
      <div className="collab-action-meta">
        {started > 0 && <span>已运行 {fmtDuration(started)}</span>}
        {!stuck && lastAct > 0 && <span>最近活动 {fmtDuration(lastAct)} 前</span>}
      </div>
    </div>
  )
}

export function CollabPanel({ convId }: { convId: string }) {
  const state = useCollabConvState(convId)
  const [flow, setFlow] = useState<SkillFlowStatus | null>(null)
  const [busy, setBusy] = useState<'retry' | 'cancel' | ''>('')
  const [actionMsg, setActionMsg] = useState('')

  useEffect(() => {
    if (!convId) return
    const load = async () => {
      void fetchCollabStatus(convId)
      try {
        const r = await apiFetch(`/api/skills/flow-status?conversation_id=${encodeURIComponent(convId)}`)
        setFlow(await r.json())
      } catch {
        setFlow(null)
      }
    }
    void load()
    const timer = setInterval(() => void load(), 5000)
    return () => clearInterval(timer)
  }, [convId])

  async function runControl(kind: 'retry' | 'cancel') {
    if (kind === 'cancel' && !window.confirm(
      '确定取消本次协作运行？已完成的阶段结果保留，控制权将交还普通对话。')) return
    setBusy(kind)
    setActionMsg('')
    try {
      const r = await apiFetch(`/api/collab/${kind}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ conversation_id: convId }),
      })
      const data = await r.json().catch(() => null)
      if (data?.ok) {
        setActionMsg(kind === 'retry'
          ? '工作包已恢复为待执行，发送消息即可重试。'
          : '已取消本次协作运行。')
      } else {
        setActionMsg(data?.error || '操作失败')
      }
    } catch (e) {
      setActionMsg(String(e))
    } finally {
      setBusy('')
      void fetchCollabStatus(convId)
    }
  }

  if (!convId) {
    return <div className="collab-empty">无活动会话</div>
  }
  if (state.loading && !state.snapshot) {
    return <div className="collab-empty">协作状态加载中…</div>
  }
  if (!state.active || !state.snapshot) {
    if (flow?.active) {
      return (
        <div className="collab-panel" data-testid="collab-panel">
          <SkillFlowCard flow={flow} />
        </div>
      )
    }
    return (
      <div className="collab-empty" data-testid="collab-inactive">
        {state.error || '当前会话未激活协作工作流（无进行中的协作运行）'}
      </div>
    )
  }
  const snap = state.snapshot
  return (
    <div className="collab-panel" data-testid="collab-panel">
      <div className="collab-run-head">
        <span className="collab-run-id">{snap.run_id}</span>
        <span className="collab-run-status" data-testid="collab-run-status">{snap.status}</span>
        {snap.handoff_status ? <span className="collab-handoff">handoff: {snap.handoff_status}</span> : null}
        {snap.progress && snap.progress.total > 0 && (
          <span className="collab-progress" data-testid="collab-progress">
            进度 {snap.progress.done}/{snap.progress.total}
          </span>
        )}
      </div>
      <CurrentActionCard convId={convId} />
      {flow?.active && <SkillFlowCard flow={flow} />}
      <div className="collab-actions" data-testid="collab-actions">
        <button data-testid="collab-retry" disabled={busy !== ''}
                onClick={() => void runControl('retry')}>重试当前工作包</button>
        <button data-testid="collab-cancel" className="collab-cancel-btn" disabled={busy !== ''}
                onClick={() => void runControl('cancel')}>取消本次运行</button>
      </div>
      {actionMsg && <div className="collab-action-msg" data-testid="collab-action-msg">{actionMsg}</div>}
      {snap.open_decisions.length > 0 && (
        <div className="collab-decisions">
          <div className="collab-sec-title">待决决策</div>
          {snap.open_decisions.map((d) => (
            <div key={d.id} className="collab-decision">{d.question}</div>
          ))}
        </div>
      )}
      {snap.stage_digests.length > 0 && (
        <div className="collab-digests">
          <div className="collab-sec-title">阶段验收摘要</div>
          {snap.stage_digests.map((d) => (
            <div key={d.stage_id} className="collab-digest">
              {d.stage_id}（rev {d.revision}）：{d.conclusion}
            </div>
          ))}
        </div>
      )}
      {snap.execution_leases && snap.execution_leases.length > 0 && (
        <div className="collab-leases">
          <div className="collab-sec-title">执行租约</div>
          {snap.execution_leases.map((l) => (
            <div key={l.operation_key} className="collab-lease">
              {l.wp_id} · {l.status}
            </div>
          ))}
        </div>
      )}
      {snap.stages.map((s) => (
        <div key={s.stage_id} className="collab-stage" data-testid={`stage-${s.stage_id}`}>
          <div className="collab-stage-head">
            <span>{s.stage_id}</span>
            <span className="collab-stage-status">{s.status}</span>
          </div>
          {s.work_packages.map((wp) => <WpRow key={wp.work_package_id} wp={wp} />)}
        </div>
      ))}
    </div>
  )
}
