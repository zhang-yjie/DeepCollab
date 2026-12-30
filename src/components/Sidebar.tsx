                                                          
                                             
                                              
                                                   
                                           
                                          
import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { confirmDialog, scenePickDialog, toast } from '../store/dialog'
import {
  clampSidebarWidth,
  clearProjectConversations,
  createConversation,
  createOptimizeConversation,
  createProject,
  deleteConversation,
  deleteProject,
  ensureBootstrapData,
  expandProject,
  fetchConversations,
  fetchOptimizeReports,
  isBootstrapDone,
  renameConversation,
  reorderConversation,
  resetRolePrefsForNewConv,
  sessionStore,
  setConversationStarred,
  setOptimizeOpen,
  setSidebarWidth,
  SIDEBAR_WIDTH_DEFAULT,
  toggleOptimizeOpen,
  toggleProjectCollapsed,
  toggleSidebarCollapsed,
  updateProjectScene,
  useActiveConvId,
  useActiveProjectId,
  useConversations,
  useConversationsLoading,
  useCollapsedProjects,
  useOptimizeOpen,
  useOptimizeReportsVersion,
  useProjects,
  useScenes,
  useSidebarCollapsed,
  useSidebarWidth,
  useRunningConvIds,
} from '../store/session'
import type { OptimizeReportItem, ProjectItem, SessionItem } from '../store/session'
import { highlightMatches } from '../lib/highlight'

                                                   
const IcArrow = ({ open }: { open: boolean }) => (
  <svg className={`sb-arrow${open ? ' sb-arrow-open' : ''}`} width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M6 3l5 5-5 5" />
  </svg>
)
const IcPlus = () => (
  <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" aria-hidden="true">
    <path d="M8 3v10M3 8h10" />
  </svg>
)
const IcTrash = () => (
  <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" aria-hidden="true">
    <path d="M2 4h12M6 4V2.5a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1V4M4 4l1 9.5a1 1 0 0 0 1 .9h4a1 1 0 0 0 1-.9L12 4" />
  </svg>
)
                               
const IcRename = () => (
  <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M11.5 2.5l2 2L5 13l-2.8.8L3 11z" />
  </svg>
)
const IcMoveTop = () => (
  <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M8 13V3M4 7l4-4 4 4" />
  </svg>
)
const IcClear = () => (
  <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M2 4h12M5.5 4V2.5h5V4M3.5 4l.8 9h7.4l.8-9M6.5 7v4M9.5 7v4" />
  </svg>
)
const IcStar = ({ filled }: { filled?: boolean }) => (
  <svg width="12" height="12" viewBox="0 0 16 16" fill={filled ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" aria-hidden="true">
    <path d="M8 1.5l1.85 4.4 4.75.4-3.7 3.1 1.1 4.6L8 11.5l-3.9 2.5 1.1-4.6-3.7-3.1 4.75-.4z" />
  </svg>
)
                                                                     
                                                           
const IcThinking = () => (
  <span className="sb-conv-thinking">
    <svg className="sb-thinking-spinner" width="10" height="10" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
      <path d="M8 2a6 6 0 0 1 6 6" />
    </svg>
  </span>
)

                                                 
const relativeTime = (iso: string): string => {
  if (!iso) return ''
  const t = new Date(iso).getTime()
  if (!Number.isFinite(t)) return ''
  const diff = Date.now() - t
  if (diff < 60_000) return '刚刚'
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`
  if (diff < 7 * 86_400_000) return `${Math.floor(diff / 86_400_000)} 天前`
  return new Date(t).toLocaleDateString()
}

const SKELETON_WIDTHS = [58, 42, 66, 50]
const CONV_PAGE = 20
const ORPHAN_KEY = '__orphan'
const REPORTS_KEY = '__reports'

const TruncTitle = ({ text, terms }: { text: string; terms?: string[] }) => {
  const ref = useRef<HTMLSpanElement>(null)
  const [cut, setCut] = useState(false)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => setCut(el.scrollWidth > el.clientWidth)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [text])
  return (
    <span ref={ref} className="sb-conv-title" title={cut ? text : undefined}>
      {terms && terms.length > 0 ? highlightMatches(text, terms, 'sb-hit') : text}
    </span>
  )
}

export function Sidebar({ onSwitchConv }: { onSwitchConv: (convId: string) => void }) {
  const conversations = useConversations()
  const loading = useConversationsLoading()
  const activeConvId = useActiveConvId()
  const projects = useProjects()
  const activeProjectId = useActiveProjectId()
  const collapsed = useSidebarCollapsed()
  // v3.41：场景配置（hook 必须在组件顶层调用，不能放进事件处理器 handleNewConv）
  const scenes = useScenes()
  // 折叠的项目集合（默认全部展开）
  const collapsedProjects = useCollapsedProjects()
  const collapsedProjs = useMemo(() => new Set(collapsedProjects), [collapsedProjects])
  // v3.32：系统优化一级菜单（展开/折叠）+ 分析报告列表
  const optimizeOpen = useOptimizeOpen()
  const [reports, setReports] = useState<OptimizeReportItem[]>([])
  // v3.73：per-conversation 运行标记 → 会话行「思考中」徽标（多会话并行时切走的会话仍标记）
  const runningConvIds = useRunningConvIds()
  const runningSet = new Set(runningConvIds)
  // v3.68：会话重命名——行尾铅笔 → 标题位变输入框（Enter/失焦保存，Esc 取消）
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameValue, setRenameValue] = useState('')
  const [convSearch, setConvSearch] = useState('')
  const [starOnly, setStarOnly] = useState(false)
  const [moreShown, setMoreShown] = useState<Record<string, number>>({})
  const booting = loading && projects.length === 0 && conversations.length === 0

  const sidebarWidth = useSidebarWidth()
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
    resizeDrag.current = { x: e.clientX, w: sidebarWidth }
    setResizing(true)
    e.currentTarget.setPointerCapture(e.pointerId)
  }

  const moveResize = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = resizeDrag.current
    if (!d) return
    sessionStore.set({ sidebarWidth: clampSidebarWidth(d.w + (e.clientX - d.x)) })
  }

  const endResize = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!resizeDrag.current) return
    resizeDrag.current = null
    setResizing(false)
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId)
    setSidebarWidth(sessionStore.get().sidebarWidth)
  }

  useEffect(() => {
    // v3.74：启动引导数据统一走 ensureBootstrapData（带退避重试，后端延迟就绪也会自动补上）
    void ensureBootstrapData()
    return () => undefined
  }, [])

  // v3.32：加载系统优化分析报告列表；切换会话后刷新（新建分析会话后立即可见）
  // v3.33：另依赖 optimizeReportsVersion——startOptimize 成功后 +1 触发重拉
  //（此前不跳转会话时 activeConvId 不变，报告列表不刷新）
  const optimizeReportsVersion = useOptimizeReportsVersion()
  useEffect(() => {
    let cancelled = false
    const loadReports = () => fetchOptimizeReports().then((rs) => {
      if (!cancelled) setReports(rs)
    })
    const bootstrapped = isBootstrapDone()
    void loadReports()
    if (!bootstrapped) void ensureBootstrapData().then((ok) => { if (!cancelled && ok) void loadReports() })
    return () => {
      cancelled = true
    }
  }, [activeConvId, optimizeReportsVersion])

  // activeProjectId 变化 → 自动展开其项目（新项目创建后立即可见会话）
  const clickToggleRef = useRef(false)
  const autoExpandRef = useRef(activeProjectId)
  useEffect(() => {
    const prev = autoExpandRef.current
    autoExpandRef.current = activeProjectId
    if (prev === activeProjectId) return
    const fromClick = clickToggleRef.current
    clickToggleRef.current = false
    if (!fromClick) expandProject(activeProjectId)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeProjectId])

  // 树形分组：一次拉全部会话，按 projectId 归属；孤儿会话（无项目）进「会话」分区
  // v3.32：skill=optimization 的系统优化分析会话不在此分区展示（单独「系统优化」菜单）
  const isOpt = (c: SessionItem) => c.skill === 'optimization'
  const searchTerms = convSearch.trim().toLowerCase().split(/\s+/).filter(Boolean)
  const searching = searchTerms.length > 0
  const filtering = searching || starOnly
  const hitTitle = (title: string) => searchTerms.every((w) => title.toLowerCase().includes(w))
  const convMatches = (c: SessionItem) => (!searching || hitTitle(c.title || '新会话')) && (!starOnly || c.starred)
  const reportMatches = (r: OptimizeReportItem) => (!searching || hitTitle(r.title || '系统优化分析')) && (!starOnly || r.starred)
  const normalConvs = conversations.filter((c) => !isOpt(c))
  const convsOf = (projId: string) => normalConvs.filter((c) => c.projectId === projId && convMatches(c))
  const orphanConvs = normalConvs.filter((c) => !c.projectId && convMatches(c))
  const shownReports = reports.filter(reportMatches)
  const hitCount = normalConvs.filter(convMatches).length + shownReports.length
  const totalCount = normalConvs.length + reports.length
  const projHitCount = normalConvs.filter((c) => c.projectId && convMatches(c)).length
  const slicePage = <T,>(key: string, list: T[]): T[] => {
    const limit = CONV_PAGE + (moreShown[key] || 0)
    return list.length > limit ? list.slice(0, limit) : list
  }
  const moreRow = (key: string, total: number, shown: number) =>
    total > shown ? (
      <button
        className="sb-more"
        onClick={() => setMoreShown((prev) => ({ ...prev, [key]: (prev[key] || 0) + CONV_PAGE }))}
      >
        显示更多（还有 {total - shown} 条）
      </button>
    ) : null
  const shownOrphans = slicePage(ORPHAN_KEY, orphanConvs)
  const pagedReports = slicePage(REPORTS_KEY, shownReports)

  // v3.49：项目场景选择（点击项目行场景徽标 / 新建会话引导时调用）——
  // 弹场景选择框 → 保存项目场景（持久化）→ 返回是否设置成功
  const pickProjectScene = async (proj: ProjectItem): Promise<boolean> => {
    // v3.88：「系统优化」为内部场景，项目场景选择不暴露
    const opts = Object.entries(scenes)
      .filter(([key]) => key !== 'system-optimization')
      .map(([key, sc]) => ({
        key,
        name: sc.name || key,
        builtin: !!sc.builtin,
      }))
    if (opts.length === 0) {
      toast('场景配置为空，请先在设置「场景」页签中配置', 'error')
      return false
    }
    const sceneKey = await scenePickDialog(opts, {
      title: '设置项目场景',
      message: `为项目「${proj.name}」选择一个应用场景，新会话将继承此场景（会话内可单独修改）：`,
    })
    if (!sceneKey) return false // 用户取消
    const updated = await updateProjectScene(proj.id, sceneKey)
    if (!updated) {
      toast('项目场景保存失败', 'error')
      return false
    }
    toast(`项目场景已设为「${scenes[sceneKey]?.name || sceneKey}」`, 'success')
    return true
  }

  // 新建项目（deep-agent 交互）：系统目录选择器直接建，项目名取文件夹 basename，
  // v3.49：创建后先设置项目应用场景（新会话继承项目场景），设置成功才自动建会话；
  // 取消则项目暂不建会话，可随时点击项目行场景徽标补设后再新建。
  const handleNewProject = async () => {
    const dir = await window.electronAPI.pickDirectory()
    if (!dir) return
    const name = dir.split(/[\\/]/).filter(Boolean).pop() || '新项目'
    const proj = await createProject(name, dir)
    if (!proj) {
      toast('创建项目失败', 'error')
      return
    }
    sessionStore.set({ activeProjectId: proj.id, activeConvId: '' })
    setConvSearch('')
    setStarOnly(false)
    await fetchConversations().finally(() => sessionStore.set({ conversationsLoading: false }))
    if (proj.already_exists) {
      toast(`该目录已存在项目「${proj.name}」，已为你打开`, 'info')
      return
    }
    if (proj.revived) {
      toast(`已恢复项目「${proj.name}」，原有项目事实继续注入`, 'success')
    }
    const sceneOk = proj.revived && proj.scene ? true : await pickProjectScene(proj)
    if (!sceneOk) {
      toast('项目未设置应用场景，可点击项目行场景徽标设置', 'info')
      return
    }
    const id = await createConversation(proj.id)
    await fetchConversations().finally(() => sessionStore.set({ conversationsLoading: false }))
    if (id) {
      // v3.72：新建会话 → 把 config 角色偏好（供应商/模型/思考档位）快照绑定到该会话
      resetRolePrefsForNewConv(id)
      onSwitchConv(id)
    }
  }

  // 系统优化菜单「+」：新建空白系统优化会话（skill=optimization，挂系统优化菜单下）
  const handleNewOptimize = async () => {
    if (!activeProjectId) {
      toast('请先打开一个项目，再新建系统优化会话', 'error')
      return
    }
    const r = await createOptimizeConversation(activeProjectId)
    if (!r) {
      toast('新建系统优化会话失败', 'error')
      return
    }
    setConvSearch('')
    setStarOnly(false)
    setOptimizeOpen(true)
    const now = new Date().toISOString()
    setReports((prev) =>
      prev.some((x) => x.id === r.id)
        ? prev
        : [
            {
              id: r.id,
              title: '系统优化',
              expertise: ['programming'],
              updatedAt: now,
              createdAt: now,
              projectId: activeProjectId,
              starred: false,
            },
            ...prev,
          ],
    )
    // v3.33：优化报告列表刷新信号 +1 → Sidebar 重拉 reports（新会话立即可见）
    sessionStore.set({ optimizeReportsVersion: sessionStore.get().optimizeReportsVersion + 1 })
    await fetchConversations()
    // v3.72：新建会话 → 把 config 角色偏好（供应商/模型/思考档位）快照绑定到该会话
    resetRolePrefsForNewConv(r.id)
    onSwitchConv(r.id)
  }

  // v3.49 新建会话：会话场景继承项目场景（不再弹框选场景）——
  // 项目未设置场景 → 明确提示「先为项目设置一个应用场景」，引导设置后再创建；
  // 会话内仍可随时在顶栏切换场景（只影响本会话）。
  const handleNewConv = async (projId: string) => {
    const proj = projects.find((p) => p.id === projId)
    if (!proj) return
    if (!proj.scene) {
      const go = await confirmDialog({
        title: '先为项目设置一个应用场景',
        message: `项目「${proj.name}」尚未设置应用场景，新会话将继承项目场景。请先为项目设置一个场景。`,
        okText: '去设置项目场景',
      })
      if (!go) return
      const sceneOk = await pickProjectScene(proj)
      if (!sceneOk) return
    }
    const id = await createConversation(projId)
    if (id) {
      setConvSearch('')
      setStarOnly(false)
      await fetchConversations().finally(() => sessionStore.set({ conversationsLoading: false }))
      // v3.72：新建会话 → 把 config 角色偏好（供应商/模型/思考档位）快照绑定到该会话
      resetRolePrefsForNewConv(id)
      onSwitchConv(id)
    }
  }

  const handleDeleteProject = async (projId: string, name: string, factCount = 0) => {
    const keep =
      factCount > 0 ? `；该项目的 ${factCount} 条事实会保留，重建同目录项目后自动恢复` : ''
    const ok = await confirmDialog({
      title: '删除项目',
      message: `删除项目「${name}」将级联删除其全部会话与消息${keep}。确认？`,
      danger: true,
      okText: '删除',
    })
    if (!ok) return
    await deleteProject(projId)
    if (factCount > 0) toast(`项目「${name}」已删除，${factCount} 条事实已保留`, 'info')
    fetchConversations().finally(() => sessionStore.set({ conversationsLoading: false }))
  }

  // v3.68：一键清空项目会话（项目保留，其下全部会话级联删除）——二次确认后调后端并刷新
  const handleClearProjectConvs = async (projId: string, name: string) => {
    const ok = await confirmDialog({
      title: '清空项目会话',
      message: `清空项目「${name}」将删除其下全部会话（项目本身保留），不可恢复。确认清空？`,
      danger: true,
      okText: '清空',
    })
    if (!ok) return
    const done = await clearProjectConversations(projId)
    if (!done) {
      toast('清空项目会话失败，请查看后端日志', 'error')
      return
    }
    toast(`已清空项目「${name}」的全部会话`, 'success')
    sessionStore.set({ activeConvId: '' })
    fetchConversations().finally(() => sessionStore.set({ conversationsLoading: false }))
  }

  // 会话重命名：进入编辑态（标题位变输入框，预填当前标题）
  const startRename = (c: SessionItem) => {
    setRenameValue(c.title || '')
    setRenamingId(c.id)
  }
  const saveRename = async (c: SessionItem) => {
    const t = renameValue.trim()
    setRenamingId(null)
    if (!t || t === c.title) return
    const ok = await renameConversation(c.id, t)
    if (!ok) toast('重命名失败', 'error')
  }
  const cancelRename = () => setRenamingId(null)

  const moveConvToTop = async (c: SessionItem) => {
    const done = await reorderConversation(c.id)
    if (!done) {
      toast('移到顶部失败，请查看后端日志', 'error')
      return
    }
    await fetchConversations()
  }

  const toggleConvStar = async (c: SessionItem) => {
    const ok = await setConversationStarred(c.id, !c.starred)
    if (!ok) toast('收藏操作失败', 'error')
  }

  const toggleReportStar = async (r: OptimizeReportItem) => {
    const next = !r.starred
    setReports((prev) => prev.map((x) => (x.id === r.id ? { ...x, starred: next } : x)))
    const ok = await setConversationStarred(r.id, next)
    if (!ok) {
      setReports((prev) => prev.map((x) => (x.id === r.id ? { ...x, starred: !next } : x)))
      toast('收藏操作失败', 'error')
    }
  }

  // ── 会话行（树内 + 孤儿区共用；zCode 风格：hover 浮现操作按钮，徽标与标题同行）──
  const renderConvRow = (c: SessionItem) => (
    <div
      key={c.id}
      className={`sb-conv${c.id === activeConvId ? ' sb-active' : ''}`}
      onClick={() => onSwitchConv(c.id)}
    >
      {runningSet.has(c.id) && <IcThinking />}
      {!runningSet.has(c.id) && (
        <button
          className="sb-pin"
          aria-label={`移到顶部 ${c.title || c.id}`}
          title="移到项目顶部"
          onClick={(e) => {
            e.stopPropagation()
            void moveConvToTop(c)
          }}
        >
          <IcMoveTop />
        </button>
      )}
      {renamingId === c.id ? (
        <input
          className="sb-conv-input"
          autoFocus
          value={renameValue}
          onChange={(e) => setRenameValue(e.target.value)}
          onFocus={(e) => e.currentTarget.select()}
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => {
            e.stopPropagation()
            if (e.key === 'Enter') void saveRename(c)
            else if (e.key === 'Escape') cancelRename()
          }}
          onBlur={() => void saveRename(c)}
          placeholder="会话标题"
        />
      ) : (
        <TruncTitle text={c.title || '新会话'} terms={searchTerms} />
      )}
      <button
        className={`sb-star${c.starred ? ' on' : ''}`}
        aria-label={c.starred ? `取消收藏会话 ${c.title || c.id}` : `收藏会话 ${c.title || c.id}`}
        title={c.starred ? '取消收藏' : '收藏会话'}
        aria-pressed={!!c.starred}
        onClick={(e) => {
          e.stopPropagation()
          void toggleConvStar(c)
        }}
      >
        <IcStar filled={!!c.starred} />
      </button>
      {                                        }
      {                                               }
      <span className="sb-conv-tail">
        {c.updatedAt && (
          <span
            className="sb-conv-time"
            title={`创建于 ${c.createdAt || '未知'} · 最后活动 ${c.updatedAt}`}
          >
            {relativeTime(c.updatedAt)}
          </span>
        )}
        <span className="sb-row-actions">
          {renamingId !== c.id && (
            <button
              className="sb-rename"
              aria-label={`重命名会话 ${c.title || c.id}`}
              title="重命名会话"
              onClick={(e) => {
                e.stopPropagation()
                startRename(c)
              }}
            >
              <IcRename />
            </button>
          )}
          <button
            className="sb-del"
            aria-label={`删除会话 ${c.title || c.id}`}
            title="删除会话"
            onClick={async (e) => {
              e.stopPropagation()
              const ok = await confirmDialog({
                title: '删除会话',
                message: `确定删除「${c.title || '新会话'}」？该会话的全部消息与协作状态将一并删除，不可恢复。`,
                danger: true,
                okText: '删除',
                cancelText: '取消',
              })
              if (!ok) return
              const done = await deleteConversation(c.id)
              if (!done) {
                toast('删除会话失败，请查看后端日志', 'error')
                return
              }
              if (c.id === activeConvId) onSwitchConv('')
            }}
          >
            <IcTrash />
          </button>
        </span>
      </span>
    </div>
  )

  return (
    <>
    <aside
      className={`sidebar${collapsed ? ' collapsed' : ''}`}
      aria-label="项目与会话列表"
      style={collapsed ? undefined : { width: sidebarWidth, transition: resizing ? 'none' : undefined }}
    >
      {                                                }
      {collapsed && (
        <div className="sb-collapsed">
          <button
            className="sb-collapse-toggle"
            title="展开侧栏（Ctrl+B）"
            aria-label="展开侧栏"
            onClick={toggleSidebarCollapsed}
          >
            <IcArrow open={false} />
          </button>
        </div>
      )}
      {!collapsed && (
        <>
          {                              }
          <div className="sb-top">
            <button className="sb-newproj-btn" onClick={handleNewProject} title="新建项目（选择工作目录，项目名取文件夹名）">
              <span>新建项目</span>
            </button>
            <button
              className="sb-collapse-toggle"
              title="收起侧栏（Ctrl+B）"
              aria-label="收起侧栏"
              onClick={toggleSidebarCollapsed}
            >
              <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M10 3l-5 5 5 5" />
              </svg>
            </button>
          </div>

          <div className="sb-search">
            <svg className="sb-search-ic" width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" aria-hidden="true">
              <circle cx="6.8" cy="6.8" r="4.3" />
              <path d="M10.2 10.2L14 14" />
            </svg>
            <input
              type="text"
              className="sb-search-input"
              value={convSearch}
              onChange={(e) => setConvSearch(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Escape') setConvSearch('') }}
              placeholder="搜索会话"
              aria-label="搜索会话"
            />
            {filtering && <span className="sb-search-count">{hitCount}/{totalCount}</span>}
            {convSearch.length > 0 && (
              <button className="sb-search-clear" aria-label="清除搜索" title="清除搜索" onClick={() => setConvSearch('')}>
                <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
                  <path d="M4 4l8 8M12 4l-8 8" />
                </svg>
              </button>
            )}
            <button
              className={`sb-search-star${starOnly ? ' on' : ''}`}
              aria-label={starOnly ? '取消只看收藏' : '只看收藏'}
              title={starOnly ? '只看收藏（已开启）' : '只看收藏'}
              aria-pressed={starOnly}
              onClick={() => setStarOnly((v) => !v)}
            >
              <IcStar filled={starOnly} />
            </button>
          </div>

          {                                            
                                                 }
          <div className="sb-sec sb-opt-sec">
            <div
              className="sb-sec-head sb-opt-head"
              role="button"
              aria-expanded={filtering || optimizeOpen}
              onClick={toggleOptimizeOpen}
            >
              <span className="sb-sec-bar" />
              <span className="sb-sec-title">系统优化</span>
              <span className="sb-sec-count">{filtering ? shownReports.length : reports.length}</span>
              <button
                className="sb-sec-add"
                aria-label="新建系统优化会话"
                title="新建系统优化会话"
                onClick={(e) => {
                  e.stopPropagation()
                  void handleNewOptimize()
                }}
              >
                <IcPlus />
              </button>
              <IcArrow open={filtering || optimizeOpen} />
            </div>
            {(filtering || optimizeOpen) && (
              <div className="sb-proj-children">
                {shownReports.length === 0 ? (
                  <div className="sb-empty">
                    {filtering ? (searching ? '没有匹配的分析' : '没有收藏的分析') : '暂无分析，点击聊天区「系统优化」按钮分析当前会话'}
                  </div>
                ) : (
                  pagedReports.map((r) => (
                    <div
                      key={r.id}
                      className={`sb-conv${r.id === activeConvId ? ' sb-active' : ''}`}
                      onClick={() => onSwitchConv(r.id)}
                    >
                      {runningSet.has(r.id) && <IcThinking />}
                      <TruncTitle text={r.title || '系统优化分析'} terms={searchTerms} />
                      <button
                        className={`sb-star${r.starred ? ' on' : ''}`}
                        aria-label={r.starred ? `取消收藏分析 ${r.title || r.id}` : `收藏分析 ${r.title || r.id}`}
                        title={r.starred ? '取消收藏' : '收藏分析'}
                        aria-pressed={!!r.starred}
                        onClick={(e) => {
                          e.stopPropagation()
                          void toggleReportStar(r)
                        }}
                      >
                        <IcStar filled={!!r.starred} />
                      </button>
                      <span className="sb-conv-tail">
                        {r.updatedAt && (
                          <span className="sb-conv-time" title={`分析时间 ${r.updatedAt}`}>
                            {relativeTime(r.updatedAt)}
                          </span>
                        )}
                        {                                                 }
                        <span className="sb-row-actions">
                          <button
                            className="sb-del"
                            aria-label={`删除分析 ${r.title || r.id}`}
                            title="删除分析（连同分析数据）"
                            onClick={async (e) => {
                              e.stopPropagation()
                              const ok = await confirmDialog({
                                title: '删除系统优化分析',
                                message: `确定删除「${r.title || '系统优化分析'}」？将同时删除该分析会话的全部数据（消息/状态/追踪），不可恢复。`,
                                okText: '删除',
                                cancelText: '取消',
                                danger: true,
                              })
                              if (!ok) return
                              await deleteConversation(r.id)
                              setReports((prev) => prev.filter((x) => x.id !== r.id))
                              if (r.id === activeConvId) onSwitchConv('')
                            }}
                          >
                            <IcTrash />
                          </button>
                        </span>
                      </span>
                    </div>
                  ))
                )}
                {moreRow(REPORTS_KEY, shownReports.length, pagedReports.length)}
              </div>
            )}
          </div>

          {                     }
          <div className="sb-sec">
            <div className="sb-sec-head">
              <span className="sb-sec-bar" />
              <span className="sb-sec-title">项目管理</span>
              <span className="sb-sec-count">{projects.length}</span>
            </div>
            {booting && (
              <div className="sb-skeleton" aria-busy="true" aria-label="正在加载项目与会话">
                {SKELETON_WIDTHS.map((w, i) => (
                  <span className="sb-skeleton-row" key={i} style={{ width: `${w}%` }} />
                ))}
              </div>
            )}
            {!loading && projects.length === 0 && !filtering && (
              <div className="sb-empty">还没有项目，点上方「新建项目」创建</div>
            )}
            {filtering && projHitCount === 0 && (
              <div className="sb-empty">{searching ? '没有匹配的会话' : '没有收藏的会话'}</div>
            )}
            {projects.map((p) => {
              const convs = convsOf(p.id)
              const shownConvs = slicePage(p.id, convs)
              if (filtering && convs.length === 0) return null
              const expanded = filtering || !collapsedProjs.has(p.id)
              return (
                <div key={p.id} className="sb-proj">
                  <div
                    className={`sb-proj-row${p.id === activeProjectId ? ' sb-active' : ''}`}
                    onClick={() => {
                      if (p.id !== activeProjectId) clickToggleRef.current = true
                      toggleProjectCollapsed(p.id)
                      sessionStore.set({ activeProjectId: p.id })
                    }}
                    title={p.workspace}
                  >
                    <IcArrow open={expanded} />
                    <span className="sb-proj-name">{p.name}</span>
                    {                                     }
                    <span
                      className={`sb-proj-scene${p.scene ? '' : ' unset'}`}
                      title={
                        p.scene
                          ? `项目场景：${scenes[p.scene]?.name || p.scene}（点击修改；新会话继承）`
                          : '项目未设置应用场景（点击设置；新会话将继承项目场景）'
                      }
                      onClick={(e) => {
                        e.stopPropagation()
                        void pickProjectScene(p)
                      }}
                    >
                      {p.scene ? scenes[p.scene]?.name || p.scene : '未设置场景'}
                    </span>
                    <span className="sb-proj-count">{convs.length}</span>
                    <span className="sb-row-actions">
                      <button
                        className="sb-clear"
                        aria-label={`清空「${p.name}」项目会话`}
                        title="清空项目所有会话"
                        onClick={(e) => {
                          e.stopPropagation()
                          void handleClearProjectConvs(p.id, p.name)
                        }}
                      >
                        <IcClear />
                      </button>
                      <button
                        className="sb-add"
                        aria-label={`在「${p.name}」新建会话`}
                        title="在该项目新建会话"
                        onClick={(e) => {
                          e.stopPropagation()
                          void handleNewConv(p.id)
                        }}
                      >
                        <IcPlus />
                      </button>
                      <button
                        className="sb-del"
                        aria-label={`删除项目 ${p.name}`}
                        title="删除项目（清理其会话；项目事实保留）"
                        onClick={(e) => {
                          e.stopPropagation()
                          void handleDeleteProject(p.id, p.name, p.fact_count ?? 0)
                        }}
                      >
                        <IcTrash />
                      </button>
                    </span>
                  </div>
                  {expanded && (
                    <div className="sb-proj-children">
                      {shownConvs.map(renderConvRow)}
                      {moreRow(p.id, convs.length, shownConvs.length)}
                    </div>
                  )}
                </div>
              )
            })}
          </div>

          {/* 会话分区：孤儿会话（无项目归属）——v3.49：会话必须绑定项目，
              本分区仅展示存量孤儿会话，不再提供新建入口 */}
          {orphanConvs.length > 0 && (
            <div className="sb-sec">
              <div className="sb-sec-head">
                <span className="sb-sec-bar" />
                <span className="sb-sec-title">会话</span>
                <span className="sb-sec-count">{orphanConvs.length}</span>
              </div>
              {shownOrphans.map(renderConvRow)}
              {moreRow(ORPHAN_KEY, orphanConvs.length, shownOrphans.length)}
            </div>
          )}
        </>
      )}
    </aside>
    {!collapsed && (
      <div
        className="sb-resizer"
        role="separator"
        aria-orientation="vertical"
        aria-label="调整侧栏宽度"
        title="拖动调整宽度，双击恢复默认"
        onPointerDown={startResize}
        onPointerMove={moveResize}
        onPointerUp={endResize}
        onPointerCancel={endResize}
        onDoubleClick={() => setSidebarWidth(SIDEBAR_WIDTH_DEFAULT)}
      />
    )}
    </>
  )
}
