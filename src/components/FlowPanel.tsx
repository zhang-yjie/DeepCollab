import { useCallback, useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { send } from '../hooks/ws-manager'
import { availableEfforts } from '../store/effortPolicy'
import { EffortSlider } from './EffortSlider'
import {
  usePipelineActiveRole,
  usePipelineConfirm,
  usePipelinePlanList,
  usePipelineRunning,
} from '../store/pipeline'
import { ROLE_COLOR, ROLE_LABEL, SUBTASK_STATUS_META, useSubtasks, type SubtaskItem } from '../store/subtasks'
import { useMessages, type FlowSeg, type ToolCallItem } from '../store/messages'
import { fmtDur } from '../lib/dur'
import { FactsPanel } from './FactsPanel'
import { CollabPanel } from './CollabPanel'
import { ToolCalls } from './ToolCallRow'
import {
  sessionStore,
  FLOW_WIDTH_DEFAULT,
  clampFlowWidth,
  setFlowWidth,
  setRoleEffort,
  setRolePref,
  setRolesCollapsed,
  useActiveConvId,
  useActiveThinkingSegIds,
  useCfgProviders,
  useFlowTab,
  useFlowWidth,
  useLiveThinkingJumpSeq,
  useRoleDots,
  useRoleEfforts,
  useRoleMeta,
  useRoleModels,
  useRoleNames,
  useRolesCollapsed,
  useStore,
  type TurnIndexItem,
} from '../store/session'
import { toast } from '../store/dialog'
import { SideChatPanel } from './SideChatPanel'
import type { RoleKey } from '../types'
import { ALL_ROLES, DEFAULT_ROLE_DOT_CHAR } from '../lib/roles'
import { highlightMatches } from '../lib/highlight'

function ProcessLog({
  convId,
  onOpenSubtask,
  onLocateMessage,
  turnIndex,
}: {
  convId: string
  onOpenSubtask?: (st: SubtaskItem) => void
  onLocateMessage?: (msgId: string) => void
  turnIndex?: TurnIndexItem[]
}) {
  const msgs = useMessages(convId)
                                                       
  const subtasks = useSubtasks(convId)
  const roleNames = useRoleNames()
  const roleDots = useRoleDots()
  const activeSegIds = useActiveThinkingSegIds()
                                        
  const [tab, setTab] = useState<'thinking' | 'tools' | 'subtasks' | 'userMsgs'>('thinking')
                                            
  const allThinkingSegs: FlowSeg[] = []
  const tools: ToolCallItem[] = []
  for (const m of msgs) {
    if (m.role === 'user' || m.role === 'system') continue
    if (m.flow) {
      for (const s of m.flow) {
        if (s.kind === 'thinking' && s.segId) allThinkingSegs.push(s)
      }
    }
    if (m.tools) tools.push(...m.tools)
  }
  const toolsNewestFirst = [...tools].reverse()
                                                              
  const last = [...msgs].reverse().find((m) => m.role !== 'user' && m.role !== 'system')
  const streaming = last?.streaming ?? false
                                          
  const liveSeg: FlowSeg | null = (() => {
    if (!last?.streaming || !last.flow) return null
    const segs = last.flow.filter((s) => s.kind === 'thinking' && s.segId)
    if (segs.length === 0) return null
    return [...segs].reverse().find((s) => !s.done) ?? segs[segs.length - 1]
  })()
                                         
  const liveFallback = last?.streaming && last.thinking ? last.thinking : ''
                                                     
  const linkedSegs =
    activeSegIds.length > 0 ? allThinkingSegs.filter((s) => s.segId && activeSegIds.includes(s.segId)) : []
  const showSegs = linkedSegs.length > 0 ? linkedSegs : liveSeg ? [liveSeg] : []
                                                
  const liveLen = liveSeg?.text.length ?? 0
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const autoScrollRef = useRef(true)
  const prevStreamingRef = useRef(streaming)
  useEffect(() => {
    if (streaming && !prevStreamingRef.current) {
      autoScrollRef.current = true
    }
    prevStreamingRef.current = streaming
  }, [streaming])
                              
  const handleScroll = useCallback(() => {
    const el = scrollRef.current
    if (!el) return
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 50
    autoScrollRef.current = atBottom
  }, [])
                         
  useEffect(() => {
    if (!streaming || tab !== 'thinking' || showSegs.length === 0) return
    if (!autoScrollRef.current) return
    queueMicrotask(() => {
      const el = scrollRef.current
      if (el) el.scrollTop = el.scrollHeight
    })
  }, [streaming, tab, liveLen]) // eslint-disable-line react-hooks/exhaustive-deps
         
  const scrollToBottom = useCallback(() => {
    const el = scrollRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
    autoScrollRef.current = true
  }, [])
                                                   
  const segRefs = useRef<Record<string, HTMLDivElement | null>>({})
  useEffect(() => {
    if (activeSegIds.length === 0) return
    setTab('thinking')
    queueMicrotask(() => {
      const el = segRefs.current[activeSegIds[0]]
      if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
    })
  }, [activeSegIds])

  const liveJumpSeq = useLiveThinkingJumpSeq()
  useEffect(() => {
    if (liveJumpSeq === 0) return
    setTab('thinking')
    const t = setTimeout(scrollToBottom, 0)
    return () => clearTimeout(t)
  }, [liveJumpSeq, scrollToBottom])
                                
  // v3.84：过程记录区常驻——不再条件隐藏（进入会话只加载最近一页时历史思考段
  // 不在窗口内，面板此前会整体消失）；无内容时各页签显示「暂无…」空态占位
  const roleKeyOf = (r: string): RoleKey =>
    r === 'main' || r === 'expert' || r === 'worker' || r === 'subtask' || r === 'inspector' ? r : 'main'
  const tabCount = (n: number) => (n > 0 ? ` ${n}` : '')
  // v3.93：对话页签（v3.91 用户消息页签更名）——数据源与聊天区迷你地图同源（turnIndex 全量轮次索引，含未
  // 加载进窗口的更早轮次）；索引未就绪/为空时回退当前窗口内的 user 消息。点击项经
  // onLocateMessage 锚定定位（已加载 → 组定位；未加载 → around_id 取附近一页后定位）
  const windowUserMsgs = msgs
    .filter((m) => m.role === 'user')
    .map((m) => ({ id: m.id, snippet: (m.content || '').replace(/\s+/g, ' ').trim().slice(0, 60) }))
  const userTurns: TurnIndexItem[] = turnIndex && turnIndex.length > 0 ? turnIndex : windowUserMsgs
  const [convSearch, setConvSearch] = useState('')
  useEffect(() => {
    setConvSearch('')
  }, [convId])
  const searchTerms = convSearch.trim().toLowerCase().split(/\s+/).filter(Boolean)
  const shownTurns =
    searchTerms.length === 0
      ? userTurns
      : userTurns.filter((t) => {
          const hay = (t.snippet || '').toLowerCase()
          return searchTerms.every((w) => hay.includes(w))
        })
  // v3.95：悬浮原文——窗口内消息给全文（压缩空白、超长截 400 字防极端 title），
  // 窗口外轮次前端只有索引摘要，回退显示 snippet
  const fullTextById = new Map<string, string>()
  for (const m of msgs) {
    if (m.role === 'user' && m.id) {
      fullTextById.set(m.id, (m.content || '').replace(/\s+/g, ' ').trim().slice(0, 400))
    }
  }
  return (
    <div className="fp-section process-log">
      {                                              }
      <div className="pl-tabs" role="tablist" aria-label="过程记录">
        <button
          role="tab"
          aria-selected={tab === 'thinking'}
          className={`pl-tab${tab === 'thinking' ? ' active' : ''}`}
          onClick={() => setTab('thinking')}
        >思考</button>
        <button
          role="tab"
          aria-selected={tab === 'tools'}
          className={`pl-tab${tab === 'tools' ? ' active' : ''}`}
          onClick={() => setTab('tools')}
        >工具{tabCount(tools.length)}</button>
        <button
          role="tab"
          aria-selected={tab === 'subtasks'}
          className={`pl-tab${tab === 'subtasks' ? ' active' : ''}`}
          onClick={() => setTab('subtasks')}
        >子任务{tabCount(subtasks.length)}</button>
        <button
          role="tab"
          aria-selected={tab === 'userMsgs'}
          className={`pl-tab${tab === 'userMsgs' ? ' active' : ''}`}
          onClick={() => setTab('userMsgs')}
        >对话{tabCount(userTurns.length)}</button>
      </div>
      {tab === 'userMsgs' && (
        <div className="pl-search">
          <input
            type="text"
            className="pl-search-input"
            value={convSearch}
            onChange={(e) => setConvSearch(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') setConvSearch('')
            }}
            placeholder="搜索对话（空格分隔多关键词）"
            aria-label="搜索对话"
          />
          {searchTerms.length > 0 && (
            <span className="pl-search-count">{shownTurns.length}/{userTurns.length}</span>
          )}
        </div>
      )}
      <div className="pl-scroll" ref={scrollRef} onScroll={handleScroll}>
        {tab === 'thinking' &&
          (showSegs.length > 0 || liveFallback ? (
            <div className="pl-block">
              {showSegs.map((seg) => {
                const role = seg.role || last?.role || 'main'
                const rk = roleKeyOf(role)
                return (
                  <div key={seg.segId} className="pl-live-item">
                    <div className="pl-role-title">
                      <span className="ring" style={{ background: ROLE_COLOR[rk] ?? '#888' }}>
                        {roleDots[role] ?? DEFAULT_ROLE_DOT_CHAR[rk] ?? '?'}
                      </span>
                      <span>{roleNames[role] ?? ROLE_LABEL[rk] ?? role}</span>
                      {                                                     }
                      {seg.done && seg.durationMs != null && (
                        <span className="pl-dur" title="思考耗时">{fmtDur(seg.durationMs / 1000)}</span>
                      )}
                    </div>
                    <div
                      className="pl-live-thinking"
                      ref={(el) => { segRefs.current[seg.segId!] = el }}
                    >{seg.text || (streaming && !seg.done ? <span className="c-muted">思考中…</span> : '')}</div>
                  </div>
                )
              })}
              {liveFallback && <div className="pl-live-thinking">{liveFallback}</div>}
            </div>
          ) : (
            <p className="c-muted">暂无正在输出的思考内容</p>
          ))}
        {tab === 'tools' &&
          (tools.length > 0 ? (
            <div className="pl-block pl-tools">
              <ToolCalls tools={toolsNewestFirst} />
            </div>
          ) : (
            <p className="c-muted">暂无工具调用记录</p>
          ))}
        {tab === 'subtasks' &&
          (subtasks.length > 0 ? (
            <div className="pl-block pl-subtasks-block">
              <ul className="rc-list pl-subtasks">
                {subtasks.map((st) => (
                  <li
                    key={st.taskId}
                    className="pl-sub"
                    onClick={() => onOpenSubtask?.(st)}
                    title="点击查看子任务详情（工具调用 / 输出流）"
                  >
                    <span className={`stat-badge ${SUBTASK_STATUS_META[st.status].cls}`}>
                      {SUBTASK_STATUS_META[st.status].label}
                    </span>
                    <span className="pl-sub-title">{st.title || st.taskId}</span>
                    {/* v3.67：已结束子任务标注耗时（start→终态） */}
                    {st.status !== 'running' && st.durationMs != null && (
                      <span className="pl-dur" title="子任务耗时">{fmtDur(st.durationMs / 1000)}</span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            <p className="c-muted">暂无子任务</p>
          ))}
        {tab === 'userMsgs' &&
          (shownTurns.length > 0 ? (
            <div className="pl-block pl-subtasks-block">
              <ul className="rc-list pl-subtasks pl-usermsgs">
                {shownTurns.map((t) => {
                  // v3.95：悬浮 title 显示原文（窗口内全文 / 窗口外索引摘要）+ 定位提示；
                  // 头部圆点经 CSS ::before 绘制，不改 DOM 结构
                  const hover = fullTextById.get(t.id) || t.snippet || '（无摘要）'
                  return (
                    <li
                      key={t.id}
                      className="pl-sub"
                      onClick={() => onLocateMessage?.(t.id)}
                      title={`${hover}\n（点击定位到聊天区对应消息）`}
                    >
                      {/* v3.94：编号隐藏——索引按窗口外全量轮次计数，序号与聊天区可见位置对不上 */}
                      <span className="pl-sub-title">{highlightMatches(t.snippet || '（无摘要）', searchTerms, 'pl-hit')}</span>
                    </li>
                  )
                })}
              </ul>
            </div>
          ) : (
            <p className="c-muted">{searchTerms.length > 0 ? '无匹配的对话' : '暂无用户消息'}</p>
          ))}
      </div>
    </div>
  )
}

// v3.65：计划进度板块——plan 工具声明的步骤列表 + step_done 完成进度
//（数据源 pipelineStore.planList：plan_emitted / plan_confirm_request / REST 详情写入）
// v3.66：全部完成后折叠归档——新任务无新计划时不占视觉焦点，点击标题可展开回顾
function PlanTodo() {
  const planList = usePipelinePlanList()
  const [collapsed, setCollapsed] = useState(planList.length > 0 && planList.every((p) => p.done))
  const doneCount = planList.filter((p) => p.done).length
  const allDone = planList.length > 0 && doneCount === planList.length
  // v3.67：折叠状态跟随完成态——全部完成 → 自动折叠归档；新计划/进行中 → 自动展开。
  // 手动点击折叠/展开不经过此 effect（deps 不变即不重跑），用户操作不会被覆盖。
  // 注意：useEffect 必须在条件 return 之前声明——hooks 数量须跨渲染恒定，
  // 否则从「无计划」到「有计划」切换时 React 报 Rendered more hooks 错
  useEffect(() => {
    if (planList.length === 0) return
    setCollapsed(allDone)
  }, [allDone, planList.length])
  // v3.84：计划面板常驻——无计划时显示「暂无计划」占位，不再整体隐藏
  //（切会话时 resetPipelineForConv 清空 planList、REST 详情未带 plan，此前面板会消失）
  if (planList.length === 0) {
    return (
      <div className="fp-section plan-todo" aria-label="计划进度">
        <div className="plan-todo-title">计划进度</div>
        <p className="c-muted plan-todo-empty">暂无计划</p>
      </div>
    )
  }
  const pct = Math.round((doneCount / planList.length) * 100)
  return (
    <div className={`fp-section plan-todo${allDone ? ' all-done' : ''}`}>
      <button
        className="plan-todo-toggle"
        onClick={() => setCollapsed((c) => !c)}
        aria-expanded={!collapsed}
        aria-label={allDone ? '计划已全部完成，点击展开/收起' : '计划进度'}
      >
        <span className="plan-todo-title">
          {allDone ? '计划 · 已全部完成' : '计划进度'}
          <span className="plan-todo-count">{doneCount}/{planList.length}</span>
        </span>
        <span className="plan-todo-chevron" aria-hidden="true">{collapsed ? '▸' : '▾'}</span>
      </button>
      {!collapsed && (
        <>
          <div className="plan-todo-bar" aria-hidden="true">
            <div className="plan-todo-fill" style={{ width: `${pct}%` }} />
          </div>
          <ul className="plan-todo-list">
            {planList.map((p) => (
              <li key={p.id} className={`plan-todo-item${p.done ? ' done' : ''}`}>
                <span className="plan-todo-check" aria-hidden="true">{p.done ? '✓' : '·'}</span>
                <span className="plan-todo-step">{p.step}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  )
}

export function FlowPanel({
  onOpenSubtask,
  onLocateMessage,
  turnIndex,
}: {
  onOpenSubtask?: (st: SubtaskItem) => void
  onLocateMessage?: (msgId: string) => void
  turnIndex?: TurnIndexItem[]
}) {
  const activeRole = usePipelineActiveRole()
  const effActiveRole: RoleKey = activeRole ?? 'main'
                                                         
                                           
  const taskRunning = usePipelineRunning()
  const pendingConfirm = usePipelineConfirm()
  const roleLocked = taskRunning && !pendingConfirm
  const roleNames = useRoleNames()
  const roleDots = useRoleDots()
                                     
  const roleEfforts = useRoleEfforts()
  const roleMeta = useRoleMeta()
                                                            
  const roleModels = useRoleModels()
  const cfgProviders = useCfgProviders()
                                            
  const collapsed = useStore(sessionStore, (s) => s.flowCollapsed)
  const rawTab = useFlowTab()
  const tab = rawTab === 'reconcile' ? 'prop' : rawTab
                                       
  const activeConvId = useActiveConvId()
                                                    
  const rolesCollapsed = useRolesCollapsed()

  const flowWidth = useFlowWidth()
  const resizeDrag = useRef<{ x: number; w: number } | null>(null)
  const [resizing, setResizing] = useState(false)

  useEffect(() => {
    if (!resizing) return
    const prevSelect = document.body.style.userSelect
    const prevCursor = document.body.style.cursor
    document.body.style.userSelect = 'none'
    document.body.style.cursor = 'col-resize'
    return () => {
      document.body.style.userSelect = prevSelect
      document.body.style.cursor = prevCursor
    }
  }, [resizing])

  const startResize = (e: ReactPointerEvent<HTMLDivElement>) => {
    e.preventDefault()
    resizeDrag.current = { x: e.clientX, w: flowWidth }
    setResizing(true)
    e.currentTarget.setPointerCapture(e.pointerId)
  }

  const moveResize = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = resizeDrag.current
    if (!d) return
    sessionStore.set({ flowWidth: clampFlowWidth(d.w + (d.x - e.clientX)) })
  }

  const endResize = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!resizeDrag.current) return
    resizeDrag.current = null
    setResizing(false)
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId)
    setFlowWidth(sessionStore.get().flowWidth)
  }

                                       
  const pickRoleModel = (r: RoleKey, providerId: string, model: string) => {
    setRolePref(r, { provider_id: providerId, model })
  }

                                    
  const pickRole = (r: RoleKey) => {
    if (roleLocked) {
      toast('任务执行中，请等待完成后再切换回答角色', 'error')
      return
    }
    if (!activeConvId) {
      toast('请先选择会话', 'error')
      return
    }
    const name = roleNames[r] ?? ROLE_LABEL[r]
    send({ type: 'set_role', role: r, conversation_id: activeConvId })
    toast(`已指定「${name}」执行，发送消息开始`, 'success')
  }

  // v3.86：刷新 = 锁定发言角色为大哥（set_role main：active_role=main + role_locked=True，
  // 固定 solo，不再解除锁定/自动判档为协作模式）
  const resetRole = () => {
    if (roleLocked) {
      toast('任务执行中，请等待完成后再重置角色', 'error')
      return
    }
    if (!activeConvId) {
      toast('请先选择会话', 'error')
      return
    }
    send({ type: 'set_role', role: 'main', conversation_id: activeConvId })
    toast(`已锁定发言角色：${roleNames.main ?? ROLE_LABEL.main}（固定 solo 模式）`, 'success')
  }

  // 待办板块已移除（v3.61 用户拍板：计划由模型自然输出在正文，不提取/不展示/不推进）
  // v3.65：恢复为「计划进度」板块（工具驱动：plan 声明 / step_done 标记完成）

  if (collapsed) {
    // 面板隐藏由顶栏「属性」按钮控制（v3.22 起无面板内伸缩按钮）
    return null
  }

  return (
    <>
      <div
        className="fp-resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整协作面板宽度"
        title="拖动调整宽度，双击恢复默认"
        onPointerDown={startResize}
        onPointerMove={moveResize}
        onPointerUp={endResize}
        onPointerCancel={endResize}
        onDoubleClick={() => setFlowWidth(FLOW_WIDTH_DEFAULT)}
      />
      <aside className="flow-panel" style={{ width: flowWidth }} aria-label="协作面板">
      {/* 页签：活动 / 咨询 / 事实 / 工作流 */}
      <div className="fp-tabs">
        <button
          className={`fp-tab${tab === 'prop' ? ' active' : ''}`}
          onClick={() => sessionStore.set({ flowTab: 'prop' })}
        >
          活动
        </button>
        <button
          className={`fp-tab${tab === 'side' ? ' active' : ''}`}
          onClick={() => sessionStore.set({ flowTab: 'side' })}
          title="侧边咨询：只读窗口，不改动主任务"
        >
          咨询
        </button>
        <button
          className={`fp-tab${tab === 'facts' ? ' active' : ''}`}
          onClick={() => sessionStore.set({ flowTab: 'facts' })}
        >
          事实
        </button>
        <button
          className={`fp-tab${tab === 'collab' ? ' active' : ''}`}
          onClick={() => sessionStore.set({ flowTab: 'collab' })}
        >
          工作流
        </button>
      </div>

      {tab === 'facts' ? (
        <FactsPanel convId={activeConvId || ''} />
      ) : tab === 'collab' ? (
        <CollabPanel convId={activeConvId || ''} />
      ) : tab === 'side' ? (
        <SideChatPanel convId={activeConvId || ''} />
      ) : (
      <>
      {                                            
                                           
                                         
                                                        
                                                                      }
      <div className="fp-section">
        <div className="panel-title role-title-row">
          <button
            className="role-toggle"
            onClick={() => setRolesCollapsed(!rolesCollapsed)}
            aria-expanded={!rolesCollapsed}
            aria-label="角色板块（点击折叠/展开）"
            title={rolesCollapsed ? '展开角色板块' : '折叠角色板块'}
          >
            <span className="role-toggle-title">角色</span>
            <span className="role-toggle-active">{roleNames[effActiveRole] ?? ROLE_LABEL[effActiveRole]}</span>
            <span className="plan-todo-chevron" aria-hidden="true">{rolesCollapsed ? '▸' : '▾'}</span>
          </button>
          {!rolesCollapsed && (
          <button
            className="role-reset-btn"
            onClick={resetRole}
            disabled={roleLocked}
            title={roleLocked ? '任务执行中，不可重置角色' : `刷新：锁定发言角色为${roleNames.main ?? ROLE_LABEL.main}`}
            aria-label={`刷新（锁定发言角色为${roleNames.main ?? ROLE_LABEL.main}）`}
          >
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M2.5 8a5.5 5.5 0 1 0 1.6-3.9" />
              <path d="M2.5 2.2v3h3" />
            </svg>
          </button>
          )}
        </div>
        {!rolesCollapsed && (
        <div className="role-efforts">
          {ALL_ROLES.map((r) => {
            const meta = roleMeta[r]
            const available = meta
              ? availableEfforts(meta.provider_id, meta.model, meta.api_format, meta.reasoning, meta.thinking_map)
              : []
            const isActive = effActiveRole === r
            const curProvider = meta?.provider_id ?? 'deepseek'
            const curModel = roleModels[r] ?? ''
            const roleLabel = roleNames[r] ?? ROLE_LABEL[r]
            return (
              <div
                key={r}
                className={`role-effort-row${isActive ? ' active' : ''}${roleLocked ? ' readonly' : ''}`}
              >
                {                            }
                <div
                  className="re-line-role"
                  onClick={() => pickRole(r)}
                  title={roleLocked
                    ? `任务执行中，不可调整「${roleLabel}」`
                    : `${roleLabel}${isActive ? '（当前执行）' : '：点击锁定发言'}`}
                  role="button"
                  aria-label={`指定${roleLabel}执行`}
                >
                  <span className="ring" style={{ background: ROLE_COLOR[r] }}>
                    {roleDots[r] ?? DEFAULT_ROLE_DOT_CHAR[r]}
                  </span>
                  <span className="re-name">{roleLabel}</span>
                  <span className="re-slider" onClick={(e) => e.stopPropagation()}>
                    <EffortSlider
                      value={roleEfforts[r] ?? 'none'}
                      onChange={(v) => setRoleEffort(r, v)}
                      available={available}
                      disabled={roleLocked}
                    />
                  </span>
                </div>
                {/* 第二行：供应商 + 大模型（联动：换供应商自动切其第一个模型） */}
                <div className="re-line-models">
                  <select
                    className="re-provider"
                    value={curProvider}
                    disabled={roleLocked}
                    aria-label={`${roleLabel}供应商`}
                    title={roleLocked ? '任务执行中，不可切换供应商' : '切换供应商'}
                    onChange={(e) => {
                      const pid = e.target.value
                      const prov = cfgProviders.find((p) => String(p?.id) === pid)
                      const models = Array.isArray(prov?.models) ? (prov.models as Array<Record<string, unknown>>) : []
                      const firstModel = String((models[0] as Record<string, unknown> | undefined)?.name ?? '').trim()
                      if (firstModel) pickRoleModel(r, pid, firstModel)
                      else setRolePref(r, { provider_id: pid })
                    }}
                  >
                    {cfgProviders.map((p) => (
                      <option key={String(p?.id)} value={String(p?.id)}>
                        {String(p?.name ?? p?.id ?? '')}
                      </option>
                    ))}
                  </select>
                  <select
                    className="re-model"
                    value={curModel}
                    disabled={roleLocked}
                    aria-label={`${roleLabel}大模型`}
                    title={roleLocked ? '任务执行中，不可切换模型' : '切换大模型'}
                    onChange={(e) => pickRoleModel(r, curProvider, e.target.value)}
                  >
                    {(() => {
                      const prov = cfgProviders.find((p) => String(p?.id) === curProvider)
                      const models = Array.isArray(prov?.models)
                        ? (prov.models as Array<Record<string, unknown>>)
                        : []
                      const names = models.map((m) => String(m?.name ?? '').trim()).filter(Boolean)
                      if (curModel && !names.includes(curModel)) names.unshift(curModel)
                      return names.map((m) => (
                        <option key={m} value={m}>{m}</option>
                      ))
                    })()}
                  </select>
                </div>
              </div>
            )
          })}
        </div>
        )}
      </div>

      {/* v3.65：计划进度板块（plan/step_done 工具驱动；无计划时隐藏） */}
      <PlanTodo />

      {/* v3.53：过程记录区（标签页：思考/工具/子任务/对话，v3.93 更名）放面板最下面； */}
      {/* v3.91：对话页签（原用户消息）点击经 onLocateMessage 锚定，turnIndex 与迷你地图同源 */}
      <ProcessLog
        convId={activeConvId || ''}
        onOpenSubtask={onOpenSubtask}
        onLocateMessage={onLocateMessage}
        turnIndex={turnIndex}
      />
      </>
      )}
      </aside>
    </>
  )
}
