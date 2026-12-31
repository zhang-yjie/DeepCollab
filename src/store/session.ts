                                                          
                                                                                    
import { createStore, useStore } from './createStore'
export { useStore }
import { apiFetch } from '../api'
import { DEFAULT_ROLE_DOTS, DEFAULT_ROLE_NAMES } from '../lib/roles'

export { DEFAULT_ROLE_DOTS, DEFAULT_ROLE_NAMES }

export interface PermissionInfo {
  tool: string
  path: string
  message: string
  requestId: string
  conversationId: string
}
export interface RecoveredInfo {
  reason: string
  degraded: boolean
  inFlight: number
  journalEntries: number
  autoResume: boolean
}
export interface SessionItem {
  id: string
  title: string
  expertise: string[]
  skill: string                                                      
  mode: string
  permissionMode: string
  costTotal: number
  tokensTotal: number
  updatedAt: string
                              
  projectId: string
                                     
  createdAt: string
  starred: boolean
}
export interface ProjectItem {
  id: string
  name: string
  workspace: string
                                    
  scene: string
  created_at: string
  updated_at: string
  conversation_count?: number
  fact_count?: number
  already_exists?: boolean
  revived?: boolean
}
export interface ReconcileStats {
  mode: string
  gate: string
  review: {
    plan_review_verdicts: unknown[]
    deliver_review_verdicts: unknown[]
    review_counter: Record<string, number>
  }
  anchor_stats: Record<string, number>
  checkpoint: Record<string, unknown>
  cost_total: number
  cost_budget: number | null
  tokens_total: number
  cache_hit_total?: number                                                    
  cache_miss_total?: number
  deliverables: unknown[]
  test_results: unknown[]
  stage_progress: unknown[]
}

export type ThemePref = 'auto' | 'dark' | 'light'

                                                                        
export interface RoleMeta {
  provider_id: string
  model: string
  api_format: string
                                             
  reasoning?: { key: string; options: string[]; default: string }
  thinking_map?: Record<string, unknown>
}

export interface SessionState {
  permissions: PermissionInfo[]
  recovered: RecoveredInfo | null
  conversations: SessionItem[]
  conversationsLoading: boolean
  settingsOpen: boolean
                                                 
  flowCollapsed: boolean
  flowTab: 'prop' | 'reconcile' | 'facts' | 'collab' | 'side'
  flowWidth: number
  // v3.xx：协作面板状态按会话独立保存（页签/折叠/角色展开），切换会话时恢复
  flowByConv: Record<string, { tab: 'prop' | 'reconcile' | 'facts' | 'collab' | 'side'; collapsed: boolean; roles: boolean }>
                                                     
                               
  activeThinkingSegIds: string[]
  liveThinkingJumpSeq: number
  theme: ThemePref
  activeConvId: string
                                       
  projects: ProjectItem[]
  activeProjectId: string
                                                   
  sidebarCollapsed: boolean
  sidebarWidth: number
  collapsedProjects: string[]
  optimizeOpen: boolean
                                                      
  roleNames: Record<string, string>
                                                  
  roleDots: Record<string, string>
                                                                 
  roleModels: Record<string, string>
                                                
  roleEfforts: Record<string, string>
                                                                     
  roleMeta: Record<string, RoleMeta>
                                                           
  configRoles: Record<string, unknown>
                                            
  cfgProviders: Array<Record<string, unknown>>
                                                                     
  rolePrefsByConv: Record<string, Record<string, RolePref>>
                                                             
  activeRolePrefs: Record<string, RolePref>
                                                       
  permissionMode: string
  convPermissionModes: Record<string, string>
  scenes: Record<string, { name: string; builtin: boolean; system_prompt?: string }>
                                                            
  optimizeReportsVersion: number
                                                                  
                                                        
  runningConvIds: string[]
  notifyTurnEnd: boolean
}

                                                    
                                                   
                        
                                                               

                                     
                                                                                        
                                           
                                                 
                                                                 
export interface RolePref {
  provider_id?: string
  model?: string
  reasoning_effort?: string
}

const THEME_KEY = 'dc-theme'
const SIDEBAR_KEY = 'dc-sidebar-collapsed'
const FLOW_KEY = 'dc-flow-collapsed' // v3.30：右侧概览面板折叠状态（顶栏「概览」按钮），重启恢复
const FLOW_WIDTH_KEY = 'dc-flow-width'
const SIDEBAR_WIDTH_KEY = 'dc-sidebar-width'
const EFFORT_VALUES: readonly string[] = ['none', 'low', 'high', 'max']
const ACTIVE_PROJECT_KEY = 'dc-active-project' // v3.74：重启后恢复上次选中的项目
const ACTIVE_CONV_KEY = 'dc-active-conv'
const COLLAPSED_PROJECTS_KEY = 'dc-collapsed-projects'
const OPTIMIZE_OPEN_KEY = 'dc-optimize-open'

function readActiveProjectId(): string {
  try {
    return localStorage.getItem(ACTIVE_PROJECT_KEY) ?? ''
  } catch {
    return ''
  }
}

export function readActiveConvId(): string {
  try {
    return localStorage.getItem(ACTIVE_CONV_KEY) ?? ''
  } catch {
    return ''
  }
}

export function readThemePref(): ThemePref {
  try {
    const v = localStorage.getItem(THEME_KEY)
    return v === 'dark' || v === 'light' ? v : 'auto'
  } catch {
    return 'auto'
  }
}

export function applyThemePref(pref: ThemePref) {
  const root = document.documentElement
  root.removeAttribute('data-theme')
  if (pref === 'dark' || pref === 'light') root.dataset.theme = pref
  window.electronAPI?.setNativeTheme?.(pref === 'light' ? 'light' : 'dark')
  try {
    localStorage.setItem(THEME_KEY, pref)
  } catch {
                
  }
}

function readSidebarCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_KEY) === '1'
  } catch {
    return false
  }
}

export function readCollapsedProjects(): string[] {
  try {
    const raw = localStorage.getItem(COLLAPSED_PROJECTS_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === 'string') : []
  } catch {
    return []
  }
}

function writeCollapsedProjects(list: string[]) {
  try {
    localStorage.setItem(COLLAPSED_PROJECTS_KEY, JSON.stringify(list))
  } catch {
    return
  }
}

export function readOptimizeOpen(): boolean {
  try {
    return localStorage.getItem(OPTIMIZE_OPEN_KEY) === '1'
  } catch {
    return false
  }
}

export function toggleProjectCollapsed(projId: string) {
  if (!projId) return
  const cur = sessionStore.get().collapsedProjects
  const next = cur.includes(projId) ? cur.filter((x) => x !== projId) : [...cur, projId]
  sessionStore.set({ collapsedProjects: next })
  writeCollapsedProjects(next)
}

export function expandProject(projId: string) {
  const cur = sessionStore.get().collapsedProjects
  if (!projId || !cur.includes(projId)) return
  const next = cur.filter((x) => x !== projId)
  sessionStore.set({ collapsedProjects: next })
  writeCollapsedProjects(next)
}

export function setOptimizeOpen(open: boolean) {
  sessionStore.set({ optimizeOpen: open })
  try {
    localStorage.setItem(OPTIMIZE_OPEN_KEY, open ? '1' : '0')
  } catch {
    return
  }
}

export function toggleOptimizeOpen() {
  setOptimizeOpen(!sessionStore.get().optimizeOpen)
}

                                         
export function toggleSidebarCollapsed() {
  const next = !sessionStore.get().sidebarCollapsed
  sessionStore.set({ sidebarCollapsed: next })
  try {
    localStorage.setItem(SIDEBAR_KEY, next ? '1' : '0')
  } catch {
                
  }
}

                                            
function readFlowCollapsed(): boolean {
  try {
    return localStorage.getItem(FLOW_KEY) === '1'
  } catch {
    return true
  }
}

                                            
export function toggleFlowCollapsed() {
  const next = !sessionStore.get().flowCollapsed
  sessionStore.set({ flowCollapsed: next })
}

export const FLOW_WIDTH_DEFAULT = 360
export const FLOW_WIDTH_MIN = 360

export function clampFlowWidth(v: number): number {
  const max = Math.max(FLOW_WIDTH_MIN, Math.floor(window.innerWidth * 0.45))
  return Math.min(Math.max(Math.round(v), FLOW_WIDTH_MIN), max)
}

export const SIDEBAR_WIDTH_DEFAULT = 260
export const SIDEBAR_WIDTH_MIN = 260

export function clampSidebarWidth(v: number): number {
  const max = Math.max(SIDEBAR_WIDTH_MIN, Math.floor(window.innerWidth * 0.45))
  return Math.min(Math.max(Math.round(v), SIDEBAR_WIDTH_MIN), max)
}

function readSidebarWidth(): number {
  try {
    const n = Number(localStorage.getItem(SIDEBAR_WIDTH_KEY))
    return Number.isFinite(n) && n > 0 ? clampSidebarWidth(n) : SIDEBAR_WIDTH_DEFAULT
  } catch {
    return SIDEBAR_WIDTH_DEFAULT
  }
}

export function setSidebarWidth(v: number) {
  const w = clampSidebarWidth(v)
  sessionStore.set({ sidebarWidth: w })
  try {
    localStorage.setItem(SIDEBAR_WIDTH_KEY, String(w))
  } catch {
    return
  }
}

function readFlowWidth(): number {
  try {
    const n = Number(localStorage.getItem(FLOW_WIDTH_KEY))
    return Number.isFinite(n) && n > 0 ? clampFlowWidth(n) : FLOW_WIDTH_DEFAULT
  } catch {
    return FLOW_WIDTH_DEFAULT
  }
}

export function setFlowWidth(v: number) {
  const w = clampFlowWidth(v)
  sessionStore.set({ flowWidth: w })
  try {
    localStorage.setItem(FLOW_WIDTH_KEY, String(w))
  } catch {
    return
  }
}

                                      

export const sessionStore = createStore<SessionState>({
  permissions: [],
  recovered: null,
  conversations: [],
  conversationsLoading: false,
  settingsOpen: false,
  flowCollapsed: readFlowCollapsed(),                                        
  flowTab: 'prop',
  flowWidth: readFlowWidth(),
  flowByConv: {},
  activeThinkingSegIds: [],                               
  liveThinkingJumpSeq: 0,
  theme: readThemePref(),
  activeConvId: '',
  projects: [],
  activeProjectId: readActiveProjectId(),
  sidebarCollapsed: readSidebarCollapsed(),
  sidebarWidth: readSidebarWidth(),
  collapsedProjects: readCollapsedProjects(),
  optimizeOpen: readOptimizeOpen(),
  roleNames: { ...DEFAULT_ROLE_NAMES },
  roleDots: { ...DEFAULT_ROLE_DOTS },
  roleModels: {},
  roleEfforts: {},
  roleMeta: {},
  configRoles: {},
  cfgProviders: [],
  rolePrefsByConv: {},
  activeRolePrefs: {},
  permissionMode: 'yolo',
  convPermissionModes: {},
  scenes: {},
  optimizeReportsVersion: 0,
  runningConvIds: [],
  notifyTurnEnd: true,
})

// v3.xx：会话切换时，把上一个会话的协作面板状态存入 flowByConv，并恢复新会话的对应状态
let prevActiveConv = sessionStore.get().activeConvId
sessionStore.subscribe(() => {
  const cur = sessionStore.get().activeConvId
  if (cur === prevActiveConv) return
  const prev = prevActiveConv
  prevActiveConv = cur // 先更新守卫，避免内部 set 重入导致无限递归
  const s = sessionStore.get()
  if (prev) {
    sessionStore.set({
      flowByConv: {
        ...s.flowByConv,
        [prev]: {
          ...(s.flowByConv[prev] ?? { roles: true }),
          tab: s.flowTab,
          collapsed: s.flowCollapsed,
        },
      },
    })
  }
  if (cur) {
    const saved = sessionStore.get().flowByConv[cur]
    sessionStore.set({
      flowCollapsed: saved?.collapsed ?? readFlowCollapsed(),
      flowTab: saved?.tab ?? 'prop',
    })
  }
})

// v3.74：项目选中态持久化——重启后恢复上次选中的项目并高亮
let prevActiveProjectId = sessionStore.get().activeProjectId
sessionStore.subscribe(() => {
  const cur = sessionStore.get().activeProjectId
  if (cur === prevActiveProjectId) return
  prevActiveProjectId = cur
  try {
    localStorage.setItem(ACTIVE_PROJECT_KEY, cur)
  } catch {
    // localStorage 不可用时忽略（不阻塞状态更新）
  }
})

let prevActiveConvId = sessionStore.get().activeConvId
sessionStore.subscribe(() => {
  const cur = sessionStore.get().activeConvId
  if (cur === prevActiveConvId) return
  prevActiveConvId = cur
  try {
    if (cur) localStorage.setItem(ACTIVE_CONV_KEY, cur)
    else localStorage.removeItem(ACTIVE_CONV_KEY)
  } catch {
  }
})

// v3.xx：协作面板「角色」板块折叠状态按会话独立读写
export function useRolesCollapsed(): boolean {
  return useStore(sessionStore, (s) => s.flowByConv[s.activeConvId]?.roles ?? true)
}
export function setRolesCollapsed(v: boolean) {
  const convId = sessionStore.get().activeConvId
  if (!convId) return
  sessionStore.set({
    flowByConv: {
      ...sessionStore.get().flowByConv,
      [convId]: { ...(sessionStore.get().flowByConv[convId] ?? { tab: 'prop', collapsed: readFlowCollapsed() }), roles: v },
    },
  })
}

                                                       
export function useRoleNames(): Record<string, string> {
  return useStore(sessionStore, (s) => s.roleNames)
}

                                              
export function useRoleDots(): Record<string, string> {
  return useStore(sessionStore, (s) => s.roleDots)
}

                                                          
export function useRoleModels(): Record<string, string> {
  return useStore(sessionStore, (s) => s.roleModels)
}

                                          
export function useRoleEfforts(): Record<string, string> {
  return useStore(sessionStore, (s) => s.roleEfforts)
}

                                              
export function useRoleMeta(): Record<string, RoleMeta> {
  return useStore(sessionStore, (s) => s.roleMeta)
}

                                          
export function useCfgProviders(): Array<Record<string, unknown>> {
  return useStore(sessionStore, (s) => s.cfgProviders)
}

                                       

                                                       
                                                           
function validEffort(v: unknown): string {
  const s = String(v ?? '').trim()
  if (EFFORT_VALUES.includes(s)) return s
  const custom = new Set<string>()
  for (const p of sessionStore.get().cfgProviders ?? []) {
    const models = (p?.models as Array<Record<string, unknown>> | undefined) ?? []
    for (const m of models) {
      const opts = (m?.reasoning as { options?: string[] } | undefined)?.options
      for (const o of opts ?? []) custom.add(String(o))
    }
  }
  return custom.has(s) ? s : ''
}

                                     
function configRoleBase(role: string): RolePref {
  const cfg = (sessionStore.get().configRoles?.[role] ?? {}) as Record<string, unknown>
  return {
    provider_id: String(cfg.provider_id ?? '').trim() || undefined,
    model: String(cfg.model ?? '').trim() || undefined,
    reasoning_effort: validEffort(cfg.reasoning_effort) || undefined,
  }
}

                                                                
export function composeRoleViews() {
  const s = sessionStore.get()
  const overrides = s.activeRolePrefs ?? {}
  const keys = Array.from(
    new Set([...Object.keys(s.configRoles ?? {}), ...Object.keys(overrides)]),
  )
  const efforts: Record<string, string> = {}
  const models: Record<string, string> = {}
  const meta: Record<string, RoleMeta> = {}
  const provById = new Map<string, Record<string, unknown>>(
    (s.cfgProviders ?? []).map((p) => [String(p?.id ?? ''), p]),
  )
  for (const rk of keys) {
    const base = configRoleBase(rk)
    const ov = (overrides[rk] ?? {}) as RolePref
    const providerId = ov.provider_id || base.provider_id || 'deepseek'
    const model = ov.model || base.model || ''
                                          
    models[rk] = model || providerId
    const prov = provById.get(providerId)
                                                               
    const modelCfg = ((prov?.models as Array<Record<string, unknown>> | undefined) ?? []).find(
      (m) => String(m?.name ?? '') === model,
    ) as { reasoning?: { key: string; options: string[]; default: string }; thinking_map?: Record<string, unknown> } | undefined
    const reasoning = modelCfg?.reasoning?.options?.length ? modelCfg.reasoning : undefined
    const thinkingMap = modelCfg?.thinking_map && typeof modelCfg.thinking_map === 'object' && Object.keys(modelCfg.thinking_map).length ? modelCfg.thinking_map : undefined
    meta[rk] = {
      provider_id: providerId,
      model,
      api_format: String(prov?.api_format ?? '').trim() || 'chat_completions',
      ...(reasoning ? { reasoning } : {}),
      ...(thinkingMap ? { thinking_map: thinkingMap } : {}),
    }
                                                                       
    efforts[rk] = validEffort(ov.reasoning_effort)
      || validEffort(base.reasoning_effort)
      || (reasoning?.default || '')
      || 'none'
  }
  sessionStore.set({ roleEfforts: efforts, roleModels: models, roleMeta: meta })
}

                                                  
export function setRoleEffort(role: string, v: string) {
  updateRolePref(role, { reasoning_effort: v })
}

                                      
export function setRolePref(role: string, patch: RolePref) {
  updateRolePref(role, patch)
}

                                                       
function updateRolePref(role: string, patch: RolePref) {
  const convId = sessionStore.get().activeConvId
  const cur = sessionStore.get().activeRolePrefs[role] ?? {}
  const next: RolePref = { ...cur }
  for (const [fk, fv] of Object.entries(patch)) {
    if (fk === 'reasoning_effort') {
      const e = validEffort(fv)
      if (e) next.reasoning_effort = e
      else delete next.reasoning_effort
    } else if (typeof fv === 'string' && fv.trim()) {
      ;(next as Record<string, string>)[fk] = fv.trim()
    } else {
      delete (next as Record<string, string>)[fk]
    }
  }
  const cleaned: RolePref = {}
  for (const [fk, fv] of Object.entries(next)) {
    if (fv) cleaned[fk as keyof RolePref] = fv as string
  }
  if (!convId) {
                                                          
    sessionStore.set({ activeRolePrefs: { ...sessionStore.get().activeRolePrefs, [role]: cleaned } })
    composeRoleViews()
    return
  }
  sessionStore.set({
    activeRolePrefs: { ...sessionStore.get().activeRolePrefs, [role]: cleaned },
    rolePrefsByConv: {
      ...sessionStore.get().rolePrefsByConv,
      [convId]: { ...(sessionStore.get().rolePrefsByConv[convId] ?? {}), [role]: cleaned },
    },
  })
  composeRoleViews()
  void saveRoleOverrides(convId)
}

                                                 

async function fetchRoleOverrides(convId: string): Promise<Record<string, RolePref> | null> {
  try {
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}/role-overrides`)
    if (!r.ok) return null
    const data = await r.json()
    return data.overrides ?? {}
  } catch {
    return null
  }
}

async function saveRoleOverrides(convId: string): Promise<boolean> {
  const overrides = sessionStore.get().rolePrefsByConv[convId] ?? {}
  try {
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}/role-overrides`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ overrides }),
    })
    return r.ok
  } catch {
    return false
  }
}

                                  
                                               
// 角色配置应用序号：仅最后一次会话切换的请求可写全局状态（防在途请求竞态）
let rolePrefsApplySeq = 0

export async function applyRolePrefs(convId: string) {
  if (!convId) return
  const seq = ++rolePrefsApplySeq
  const cached = sessionStore.get().rolePrefsByConv[convId]
  let overrides: Record<string, RolePref>
  if (cached !== undefined) {
    overrides = cached
  } else {
    const fetched = await fetchRoleOverrides(convId)
    // 序号守卫：等待期间又发生了会话切换，本次为过期请求，整体丢弃
    if (seq !== rolePrefsApplySeq) return
    if (fetched === null) {
      // 失败路径守卫：仅当仍是当前活动会话时才回退默认，避免清空新会话的模型配置
      if (sessionStore.get().activeConvId === convId) {
        sessionStore.set({ activeRolePrefs: {} })
        composeRoleViews()
      }
      return
    }
    if (Object.keys(fetched).length === 0) {
      // 空覆盖：用 config 快照绑定该会话（首开自动持久化）
      if (Object.keys(sessionStore.get().configRoles ?? {}).length === 0) {
        if (sessionStore.get().activeConvId === convId) {
          sessionStore.set({ activeRolePrefs: {} })
          composeRoleViews()
        }
        return
      }
      const snapshot: Record<string, RolePref> = {}
      for (const rk of Object.keys(sessionStore.get().configRoles ?? {})) {
        const base = configRoleBase(rk)
        const entry: RolePref = {}
        if (base.provider_id) entry.provider_id = base.provider_id
        if (base.model) entry.model = base.model
        if (base.reasoning_effort) entry.reasoning_effort = base.reasoning_effort
        if (Object.keys(entry).length) snapshot[rk] = entry
      }
      overrides = snapshot
      sessionStore.set({
        rolePrefsByConv: { ...sessionStore.get().rolePrefsByConv, [convId]: snapshot },
      })
      await saveRoleOverrides(convId)
    } else {
      overrides = fetched
      sessionStore.set({
        rolePrefsByConv: { ...sessionStore.get().rolePrefsByConv, [convId]: fetched },
      })
    }
  }
  // 双重守卫：序号最新且仍是当前活动会话，才写全局视图
  if (seq === rolePrefsApplySeq && sessionStore.get().activeConvId === convId) {
    sessionStore.set({ activeRolePrefs: overrides })
    composeRoleViews()
  }
}

// 新建会话：config 快照绑定 + PUT 持久化
export function resetRolePrefsForNewConv(convId: string) {
  if (!convId) return
                                                           
                                                   
  if (Object.keys(sessionStore.get().configRoles ?? {}).length === 0) return
  const snapshot: Record<string, RolePref> = {}
  for (const rk of Object.keys(sessionStore.get().configRoles ?? {})) {
    const base = configRoleBase(rk)
    const entry: RolePref = {}
    if (base.provider_id) entry.provider_id = base.provider_id
    if (base.model) entry.model = base.model
    if (base.reasoning_effort) entry.reasoning_effort = base.reasoning_effort
    if (Object.keys(entry).length) snapshot[rk] = entry
  }
  sessionStore.set({
    rolePrefsByConv: { ...sessionStore.get().rolePrefsByConv, [convId]: snapshot },
    activeRolePrefs: sessionStore.get().activeConvId === convId ? snapshot : sessionStore.get().activeRolePrefs,
  })
  composeRoleViews()
  void saveRoleOverrides(convId)
}

                                                       
                  
export function syncRoleNames(cfgRoles: Record<string, unknown> | undefined) {
  const names: Record<string, string> = {}
  for (const [rk, rv] of Object.entries(cfgRoles ?? {})) {
    const n = String((rv as Record<string, unknown>)?.name ?? '')
    if (n) names[rk] = n
  }
  if (Object.keys(names).length) sessionStore.set({ roleNames: names })
}

                                                 
                                             
export function syncRoleDots(cfgRoles: Record<string, unknown> | undefined) {
  const dots: Record<string, string> = {}
  for (const [rk, rv] of Object.entries(cfgRoles ?? {})) {
    const d = String((rv as Record<string, unknown>)?.dot ?? '').trim()
    if (d) dots[rk] = d
  }
  if (Object.keys(dots).length) sessionStore.set({ roleDots: dots })
}

                                                              
                                                
                              
export function syncRoleModels(cfgRoles: Record<string, unknown> | undefined) {
  sessionStore.set({ configRoles: { ...(cfgRoles ?? {}) } })
  composeRoleViews()
}

                                                                 
                                                    
export function syncRoleEfforts(cfgRoles: Record<string, unknown> | undefined) {
  try {
    localStorage.removeItem('dc-thinking-effort')
    for (const rk of ['main', 'expert', 'worker', 'subtask', 'inspector']) {
      localStorage.removeItem(`dc-thinking-effort-${rk}`)
    }
  } catch {
                
  }
  sessionStore.set({ configRoles: { ...(cfgRoles ?? {}) } })
  composeRoleViews()
}

                                                     
                            
export function syncRoleMeta(
  cfg: { roles?: Record<string, unknown>; providers?: Array<Record<string, unknown>> } | null | undefined,
) {
  sessionStore.set({
    cfgProviders: Array.isArray(cfg?.providers) ? [...cfg.providers] : [],
    configRoles: { ...((cfg?.roles as Record<string, unknown>) ?? {}) },
  })
  composeRoleViews()
}
export function usePermission(): PermissionInfo | null {
  return useStore(sessionStore, (s) => s.permissions[0] ?? null)
}
export function usePermissions(): PermissionInfo[] {
  return useStore(sessionStore, (s) => s.permissions)
}
export function usePermissionMode(): string {
  return useStore(sessionStore, (s) => s.convPermissionModes[s.activeConvId] || s.conversations.find((c) => c.id === s.activeConvId)?.permissionMode || s.permissionMode)
}
export function setPermissionMode(mode: string) {
  sessionStore.set({ permissionMode: mode })
}
export function setConvPermissionMode(convId: string, mode: string) {
  const s = sessionStore.get()
  sessionStore.set({
    convPermissionModes: { ...s.convPermissionModes, [convId]: mode },
    conversations: s.conversations.map((c) => (c.id === convId ? { ...c, permissionMode: mode } : c)),
  })
}
export function useScenes(): Record<string, { name: string; builtin: boolean; system_prompt?: string }> {
  return useStore(sessionStore, (s) => s.scenes)
}
export function setScenes(scenes: Record<string, { name: string; builtin: boolean; system_prompt?: string }>) {
  sessionStore.set({ scenes })
}
export function useRecovered(): RecoveredInfo | null {
  return useStore(sessionStore, (s) => s.recovered)
}
export function useConversations(): SessionItem[] {
  return useStore(sessionStore, (s) => s.conversations)
}
export function useConversationsLoading(): boolean {
  return useStore(sessionStore, (s) => s.conversationsLoading)
}
export function useSettingsOpen(): boolean {
  return useStore(sessionStore, (s) => s.settingsOpen)
}
export function useFlowTab(): 'prop' | 'reconcile' | 'facts' | 'collab' | 'side' {
  return useStore(sessionStore, (s) => s.flowTab)
}
export function useFlowWidth(): number {
  return useStore(sessionStore, (s) => s.flowWidth)
}

                                              
                                 
export function useActiveThinkingSegIds(): string[] {
  return useStore(sessionStore, (s) => s.activeThinkingSegIds)
}

   
                                            
                                         
                                    
   
export function revealThinkingSeg(segId: string | string[]) {
  const ids = Array.isArray(segId) ? segId : [segId]
  sessionStore.set({
    flowCollapsed: false,
    flowTab: 'prop',
    activeThinkingSegIds: [],
  })
                                            
                                         
  queueMicrotask(() => {
    sessionStore.set({ activeThinkingSegIds: ids })
  })
}
export function useLiveThinkingJumpSeq(): number {
  return useStore(sessionStore, (s) => s.liveThinkingJumpSeq)
}

export function jumpToLiveThinking() {
  sessionStore.set({
    flowCollapsed: false,
    flowTab: 'prop',
    activeThinkingSegIds: [],
    liveThinkingJumpSeq: sessionStore.get().liveThinkingJumpSeq + 1,
  })
}
export function useTheme(): ThemePref {
  return useStore(sessionStore, (s) => s.theme)
}
export function useActiveConvId(): string {
  return useStore(sessionStore, (s) => s.activeConvId)
}
export function useProjects(): ProjectItem[] {
  return useStore(sessionStore, (s) => s.projects)
}
export function useActiveProjectId(): string {
  return useStore(sessionStore, (s) => s.activeProjectId)
}
export function useSidebarCollapsed(): boolean {
  return useStore(sessionStore, (s) => s.sidebarCollapsed)
}
export function useSidebarWidth(): number {
  return useStore(sessionStore, (s) => s.sidebarWidth)
}
export function useCollapsedProjects(): string[] {
  return useStore(sessionStore, (s) => s.collapsedProjects)
}
export function useOptimizeOpen(): boolean {
  return useStore(sessionStore, (s) => s.optimizeOpen)
}

                                              
                                                
                                       

const runningConvIdsSet = new Set<string>()

                                                     
export function setRunningConvId(convId: string, on: boolean) {
  if (!convId) return
  const changed = on ? !runningConvIdsSet.has(convId) : runningConvIdsSet.delete(convId)
  if (on) runningConvIdsSet.add(convId)
  if (changed) sessionStore.set({ runningConvIds: Array.from(runningConvIdsSet) })
}

                                                
export function isConversationRunning(convId: string): boolean {
  return convId ? runningConvIdsSet.has(convId) : false
}

                                   
export function useRunningConvIds(): string[] {
  return useStore(sessionStore, (s) => s.runningConvIds)
}

                                               

export function permissionEventToStore(ev: {
  type: string
  tool?: string
  path?: string
  message?: string
  request_id?: string
  conversation_id?: string
}) {
  if (ev.type !== 'permission_prompt') return
  const next: PermissionInfo = {
    tool: ev.tool ?? '',
    path: ev.path ?? '',
    message: ev.message ?? '',
    requestId: ev.request_id ?? '',
    conversationId: ev.conversation_id ?? '',
  }
  const cur = sessionStore.get().permissions ?? []
  const already = cur.some((p) => p.requestId === next.requestId)
  if (already) return
  sessionStore.set({ permissions: [...cur, next] })
}

export function dismissPermission(requestId: string) {
  const cur = sessionStore.get().permissions ?? []
  sessionStore.set({ permissions: cur.filter((p) => p.requestId !== requestId) })
}

export function recoveredEventToStore(ev: {
  type: string
  recovery_reason?: string
  degraded?: boolean
  in_flight?: number
  journal_entries?: number
  auto_resume?: boolean
}) {
  if (ev.type !== 'pipeline_recovered') return
  sessionStore.set({
    recovered: {
      reason: ev.recovery_reason ?? '',
      degraded: ev.degraded ?? false,
      inFlight: ev.in_flight ?? 0,
      journalEntries: ev.journal_entries ?? 0,
      autoResume: ev.auto_resume ?? false,
    },
  })
}

                                          

// v3.74：Raw 版——null 表示请求失败（与「成功但为空」区分，供启动重试判定）
export async function fetchConversationsRaw(projectId?: string): Promise<SessionItem[] | null> {
  try {
    const q = projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''
    const r = await apiFetch(`/api/conversations${q}`)
    if (!r.ok) return null
    const data = await r.json()
    const list = data.conversations as Array<Record<string, unknown>> | undefined
    if (!Array.isArray(list)) return null // 后端未就绪（{error: ...}）等异常响应视为失败
    const items: SessionItem[] = list.map((c) => ({
      id: String(c.id ?? ''),
      title: String(c.title ?? ''),
      expertise: Array.isArray(c.expertise) ? (c.expertise as string[]) : [],
      skill: String(c.skill ?? ''),
      mode: String(c.mode ?? ''),
      permissionMode: String(c.permission_mode ?? ''),
      costTotal: Number(c.cost_total ?? 0),
      tokensTotal: Number(c.tokens_total ?? 0),
      updatedAt: String(c.updated_at ?? ''),
      createdAt: String(c.created_at ?? ''),
      projectId: String(c.project_id ?? ''),
      starred: Boolean(c.starred),
    }))
    sessionStore.set({ conversations: items })
    return items
  } catch {
    return null
  }
}

export async function fetchConversations(projectId?: string): Promise<SessionItem[]> {
  return (await fetchConversationsRaw(projectId)) ?? []
}

export async function createConversation(projectId?: string, scene?: string): Promise<string> {
  try {
    const r = await apiFetch('/api/conversations', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...(projectId ? { project_id: projectId } : {}), ...(scene ? { scene } : {}) }),
    })
    const data = await r.json()
    return data.conversation_id ?? ''
  } catch {
    return ''
  }
}

                                                         
export async function createOptimizeConversation(projectId: string): Promise<{ id: string; scene?: string } | null> {
  try {
    const r = await apiFetch('/api/optimize/new', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: projectId }),
    })
    const data = await r.json()
    if (!data.ok || !data.conversation_id) return null
    return { id: String(data.conversation_id), scene: String(data.scene ?? '') }
  } catch {
    return null
  }
}

                                 

export interface EvolveVersion {
  tag: string
  label: string
  summary: string
  created: string
  is_current: boolean
}

export async function fetchEvolveVersions(): Promise<EvolveVersion[]> {
  try {
    const r = await apiFetch('/api/evolve/versions')
    if (!r.ok) return []
    const data = await r.json()
    return Array.isArray(data.versions) ? (data.versions as EvolveVersion[]) : []
  } catch {
    return []
  }
}

export async function evolveRestart(label?: string): Promise<{ ok: boolean; tag?: string; message?: string }> {
  try {
    const r = await apiFetch('/api/evolve/restart', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...(label ? { label } : {}) }),
    })
    return await r.json()
  } catch {
    return { ok: false, message: '网络错误' }
  }
}

export async function evolveRestore(tag: string): Promise<{ ok: boolean; tag?: string; message?: string }> {
  try {
    const r = await apiFetch('/api/evolve/restore', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tag }),
    })
    return await r.json()
  } catch {
    return { ok: false, message: '网络错误' }
  }
}

                                          

export interface OptimizeReportItem {
  id: string
  title: string
  expertise: string[]
  updatedAt: string
  createdAt: string
  projectId: string
  starred: boolean
}

export async function fetchOptimizeReports(): Promise<OptimizeReportItem[]> {
  try {
    const r = await apiFetch('/api/optimize/reports')
    if (!r.ok) return []
    const data = await r.json()
                                                  
    if (!data || typeof data !== 'object' || 'error' in data) return []
    return ((data.reports ?? []) as Array<Record<string, unknown>>).map((c) => ({
      id: String(c.id ?? ''),
      title: String(c.title ?? ''),
      expertise: Array.isArray(c.expertise) ? (c.expertise as string[]) : [],
      updatedAt: String(c.updated_at ?? ''),
      createdAt: String(c.created_at ?? ''),
      projectId: String(c.project_id ?? ''),
      starred: Boolean(c.starred),
    }))
  } catch {
    return []
  }
}

                                                      
export function useOptimizeReportsVersion(): number {
  return useStore(sessionStore, (s) => s.optimizeReportsVersion)
}

                                           
                                                                   
                                                    

export async function switchConversationScene(convId: string, scene: string): Promise<{ ok: boolean; switched: boolean; folded: boolean; scene: string; error?: string }> {
  try {
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}/expertise`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scene }),
    })
    const data = await r.json()
    const ok = r.ok && data.ok !== false
    if (ok && data.scene) {
                                                   
      const convs = sessionStore.get().conversations.map((c) =>
        c.id === convId ? { ...c, expertise: [String(data.scene)] } : c,
      )
      sessionStore.set({ conversations: convs })
    }
    return {
      ok,
      switched: !!data.switched,
      folded: !!data.folded,
      scene: String(data.scene ?? ''),
      error: data.error ? String(data.error) : undefined,
    }
  } catch {
    return { ok: false, switched: false, folded: false, scene: '', error: '网络错误' }
  }
}

                  
                                            
                                           

export function sceneUpdatedToStore(ev: { type: string; conversation_id?: string; scene?: string; expertise?: string[] }) {
  if (ev.type !== 'scene_updated') return
  const convId = ev.conversation_id ?? ''
  const scene = ev.scene ?? (ev.expertise?.[0] ?? '')
  if (!convId || !scene) return
  const convs = sessionStore.get().conversations.map((c) =>
    c.id === convId ? { ...c, expertise: [scene] } : c,
  )
  sessionStore.set({ conversations: convs })
}

                                             
                                 
                                          

export function conversationTitleToStore(ev: { type: string; conversation_id?: string; title?: string }) {
  if (ev.type !== 'conversation_title') return
  const convId = ev.conversation_id ?? ''
  const title = String(ev.title ?? '').trim()
  if (!convId || !title) return
  const convs = sessionStore.get().conversations.map((c) =>
    c.id === convId ? { ...c, title } : c,
  )
  sessionStore.set({ conversations: convs })
}

                                           

// v3.74：Raw 版——null 表示请求失败（与「成功但为空」区分，供启动重试判定）
export async function fetchProjectsRaw(): Promise<ProjectItem[] | null> {
  try {
    const r = await apiFetch('/api/projects')
    if (!r.ok) return null
    const data = await r.json()
    const list = data.projects as ProjectItem[] | undefined
    if (!Array.isArray(list)) return null
    sessionStore.set({ projects: list })
    return list
  } catch {
    return null
  }
}

export async function fetchProjects(): Promise<ProjectItem[]> {
  return (await fetchProjectsRaw()) ?? []
}

export async function createProject(name: string, workspace: string, scene?: string): Promise<ProjectItem | null> {
  try {
    const r = await apiFetch('/api/projects', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, workspace, ...(scene ? { scene } : {}) }),
    })
    const data = await r.json()
    if (!data.ok) return null
    await fetchProjects()
    return (data.project as ProjectItem) ?? null
  } catch {
    return null
  }
}

                                           
export async function updateProjectScene(projId: string, scene: string): Promise<ProjectItem | null> {
  try {
    const r = await apiFetch(`/api/projects/${encodeURIComponent(projId)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scene }),
    })
    const data = await r.json()
    if (!data.ok) return null
    const proj = data.project as ProjectItem
    if (proj) {
      const s = sessionStore.get()
      sessionStore.set({ projects: s.projects.map((p) => (p.id === projId ? { ...p, ...proj } : p)) })
    }
    return proj ?? null
  } catch {
    return null
  }
}

export async function deleteProject(projId: string): Promise<boolean> {
  try {
    const r = await apiFetch(`/api/projects/${encodeURIComponent(projId)}`, { method: 'DELETE' })
    const data = await r.json()
    if (!data.ok) return false
    const s = sessionStore.get()
    sessionStore.set({
      projects: s.projects.filter((p) => p.id !== projId),
                        
      activeProjectId: s.activeProjectId === projId ? '' : s.activeProjectId,
    })
    return true
  } catch {
    return false
  }
}

export async function deleteConversation(convId: string): Promise<boolean> {
  try {
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}`, { method: 'DELETE' })
    const data = await r.json()
    if (data.ok) {
      sessionStore.set({ conversations: sessionStore.get().conversations.filter((c) => c.id !== convId) })
      return true
    }
    return false
  } catch {
    return false
  }
}

                                                 
export async function renameConversation(convId: string, title: string): Promise<boolean> {
  try {
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title }),
    })
    const data = await r.json()
    if (data.ok) {
      sessionStore.set({
        conversations: sessionStore.get().conversations.map((c) => (c.id === convId ? { ...c, title: String(data.title ?? title) } : c)),
      })
      return true
    }
    return false
  } catch {
    return false
  }
}

                                         
export async function clearProjectConversations(projId: string): Promise<boolean> {
  try {
    const r = await apiFetch(`/api/projects/${encodeURIComponent(projId)}/conversations`, { method: 'DELETE' })
    const data = await r.json()
    return !!data.ok
  } catch {
    return false
  }
}

export async function reorderConversation(convId: string): Promise<boolean> {
  try {
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}/reorder`, { method: 'PUT' })
    const data = await r.json()
    return !!data.ok
  } catch {
    return false
  }
}

export async function setConversationStarred(convId: string, starred: boolean): Promise<boolean> {
  sessionStore.set({
    conversations: sessionStore.get().conversations.map((c) =>
      c.id === convId ? { ...c, starred } : c,
    ),
  })
  let ok = false
  try {
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}/starred`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ starred }),
    })
    const data = await r.json()
    ok = !!data.ok
  } catch {
    ok = false
  }
  if (!ok) {
    sessionStore.set({
      conversations: sessionStore.get().conversations.map((c) =>
        c.id === convId ? { ...c, starred: !starred } : c,
      ),
    })
  }
  return ok
}

                                        
export async function clearConversationContext(convId: string): Promise<boolean> {
  try {
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}/context`, { method: 'DELETE' })
    const data = await r.json()
    return !!data.ok
  } catch {
    return false
  }
}

                                                   
export interface KnowledgeStatus {
  enabled: boolean
  dir: string
  total: number
  error?: string
}

export async function fetchKnowledgeStatus(): Promise<KnowledgeStatus | null> {
  try {
    const r = await apiFetch('/api/knowledge/status')
    if (!r.ok) return null
    return await r.json()
  } catch {
    return null
  }
}

                                              
export async function reindexKnowledge(dir: string): Promise<{ ok: boolean; scanned?: number; indexed?: number; changed?: number; dir?: string; error?: string }> {
  try {
    const r = await apiFetch('/api/knowledge/reindex', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dir }),
    })
    return await r.json()
  } catch (e) {
    return { ok: false, error: String(e) }
  }
}

                                         

export interface ConversationDetail {
  conv_id: string
  messages: Array<Record<string, unknown>>
  mode: string
  gate: string
  cost_total: number
  active_role?: string                            
  role_locked?: boolean
                                                  
  plan_list?: import('../types').PlanStep[]
  stage_list?: Array<Record<string, unknown>>
  confirm_kind?: string
  requirement_confirm?: string
  need_split?: boolean
                                                   
                                                        
  turn_done?: boolean
  abort_reason?: string
  turn_running?: boolean
  has_more?: boolean
}

                                             
export interface FetchMessagesOptions {
  afterId?: number
  beforeId?: number
  aroundId?: number
  limit?: number
}

export async function fetchConversationMessages(
  convId: string,
  opts: FetchMessagesOptions | number = 0,
): Promise<ConversationDetail | null> {
  try {
    const o: FetchMessagesOptions = typeof opts === 'number' ? { afterId: opts } : opts
    const p = new URLSearchParams()
    if ((o.afterId ?? 0) > 0) p.set('after_id', String(o.afterId))
    if ((o.beforeId ?? 0) > 0) p.set('before_id', String(o.beforeId))
    if ((o.aroundId ?? 0) > 0) p.set('around_id', String(o.aroundId))
    if ((o.limit ?? 0) > 0) p.set('limit', String(o.limit))
    const q = p.toString()
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}/messages${q ? `?${q}` : ''}`)
    if (!r.ok) return null
    return await r.json()
  } catch {
    return null
  }
}

export interface TurnIndexItem {
  id: string
  snippet: string
}

/** 后端错误载荷（200 + {"error": ...}）判定：分页/定位失败时保持原状态可重试。 */
export function isApiError(detail: unknown): boolean {
  return !!detail && typeof detail === 'object' && 'error' in (detail as Record<string, unknown>)
}

/** 用户消息锚点索引（迷你地图 + FlowPanel 用户消息页签共用）：最近 500 条 user 消息 (id, 摘要)。 */
export async function fetchConversationMessageIndex(convId: string): Promise<TurnIndexItem[] | null> {
  try {
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}/messages/index?limit=500`)
    if (!r.ok) return null
    const data = (await r.json()) as { turns?: Array<{ id?: unknown; snippet?: unknown }> }
    if (!Array.isArray(data.turns)) return null
    return data.turns.map((t) => ({ id: String(t.id ?? ''), snippet: String(t.snippet ?? '') }))
  } catch {
    return null
  }
}

export interface ConfigPayload {
  providers: Array<Record<string, unknown>>
  roles: Record<string, unknown>
  temperature: number | null
  budget: Record<string, unknown>
  trace_enabled: boolean
  notify_turn_end?: boolean
  guards?: Record<string, unknown>
  command_allow_prefixes: string[]
  checkpoint: Record<string, unknown>
  force_skill: string
                                          
  permission_mode: string
                                                           
  context?: Record<string, unknown>
                                               
  preferences?: Record<string, string>
                                                   
                          
                                             
  cognitive_hints?: string
  flows?: Record<string, unknown>
  scenes?: Record<string, { name: string; builtin: boolean; system_prompt?: string }>
                                                                      
                                                       
  llm?: { max_input_tokens?: number; max_tokens?: number }
                                             
  knowledge_base_dir?: string
  web_search?: { deepseek_enabled?: boolean; deepseek_api_key?: string }
  image_gen?: ImageGenConfig
  video_gen?: VideoGenConfig
  databases?: DatabasesConfig
  memory_global_path?: string
}

export interface ImageGenConfig {
  source: string
  provider_id: string
  base_url: string
  api_key: string
  model: string
  mode: string
  size: string
  quality: string
  watermark: boolean | null
  async: { poll_interval_s?: number; timeout_s?: number }
  configured?: boolean
}

export interface VideoGenConfig {
  protocol: string
  provider_id: string
  base_url: string
  api_key: string
  model: string
  size: string
  duration: number
  fps: number
  with_audio: boolean
  quality: string
  async: { poll_interval_s?: number; timeout_s?: number }
  configured?: boolean
}

export interface DbConnectionConfig {
  id: string
  name: string
  type: string
  host: string
  port: number
  user: string
  password: string
  database: string
  charset: string
  max_rows: number
  timeout_s: number
  readonly: boolean
  enabled: boolean
}

export interface DbDriverType {
  type: string
  label: string
  implemented: boolean
}

export interface DatabasesConfig {
  connections: DbConnectionConfig[]
  max_rows?: number
  timeout_s?: number
  types?: DbDriverType[]
}


export async function fetchConfig(): Promise<ConfigPayload | null> {
  try {
    const r = await apiFetch('/api/config')
    if (!r.ok) return null
    return await r.json()
  } catch {
    return null
  }
}

// v3.74：把后端 config 一次性同步进全局 store（角色名称/圆点/模型/档位/元数据 + 权限/确认模式 + 场景）
export function applyConfigToStore(c: ConfigPayload | null | undefined) {
  if (!c) return
  const roles = (c.roles ?? {}) as Record<string, unknown>
  syncRoleNames(roles)
  syncRoleDots(roles)
  syncRoleModels(roles)
  syncRoleEfforts(roles)
  syncRoleMeta(c)
  setPermissionMode(String(c.permission_mode ?? 'yolo'))
  setScenes(((c.scenes as Record<string, { name: string; builtin: boolean; system_prompt?: string }>) ?? {}))
  sessionStore.set({ notifyTurnEnd: c.notify_turn_end !== false })
}

export interface RetryOpts {
  delayMs?: number
  maxTries?: number
  fastDelayMs?: number
  fastTries?: number
}

// v3.88/v3.99：启动引导重试——前 fastTries 次快速重试（默认 12 次 × 500ms，覆盖后端进程从
// 拉起到可服务的秒级空窗），之后指数退避（3s→6s→12s…，默认最多 16 次）；fn 返回 null 视为失败，成功即停
export async function retryWithBackoff<T>(fn: () => Promise<T | null>, opts: RetryOpts = {}): Promise<T | null> {
  const { delayMs = 3000, maxTries = 16, fastDelayMs = 500, fastTries = 12 } = opts
  let attempt = 0
  for (;;) {
    let out: T | null = null
    try {
      out = await fn()
    } catch {
      out = null
    }
    if (out !== null) return out
    attempt += 1
    if (attempt >= maxTries) return null
    const wait = attempt <= fastTries ? fastDelayMs : delayMs * 2 ** (attempt - fastTries - 1)
    await new Promise((resolve) => setTimeout(resolve, wait))
  }
}

// v3.74：启动引导数据（config + 项目 + 会话）——in-flight 去重 + 成功后短路；
// 后端延迟就绪时自动指数退避重试，彻底解决「启动期拉取失败后永不重试」导致列表/角色面板空白。
let bootstrapDone = false
let bootstrapInFlight: Promise<boolean> | null = null

export function isBootstrapDone(): boolean {
  return bootstrapDone
}

export function ensureBootstrapData(opts: RetryOpts = {}): Promise<boolean> {
  if (bootstrapDone) return Promise.resolve(true)
  if (bootstrapInFlight) return bootstrapInFlight
  sessionStore.set({ conversationsLoading: true })
  bootstrapInFlight = (async () => {
    try {
      const [cfg, projs, convs] = await Promise.all([
        retryWithBackoff(() => fetchConfig(), opts),
        retryWithBackoff(() => fetchProjectsRaw(), opts),
        retryWithBackoff(() => fetchConversationsRaw(), opts),
      ])
      if (cfg) applyConfigToStore(cfg)
      const ok = cfg !== null && projs !== null && convs !== null
      if (ok) bootstrapDone = true
      return ok
    } finally {
      sessionStore.set({ conversationsLoading: false })
      bootstrapInFlight = null
    }
  })()
  return bootstrapInFlight
}

export function resetBootstrapForTest() {
  bootstrapDone = false
  bootstrapInFlight = null
}

export interface ConfigDefaults {
  cognitive_hints: string
  scenes?: Record<string, { name: string; system_prompt?: string }>
}

export async function fetchConfigDefaults(): Promise<ConfigDefaults | null> {
  try {
    const r = await apiFetch('/api/config/defaults')
    if (!r.ok) return null
    return await r.json()
  } catch {
    return null
  }
}

export async function saveConfig(
  patch: Partial<{ providers: unknown[]; deleted_providers: string[]; temperature: number; command_allow_prefixes: string[]; force_skill: string; budget: Record<string, unknown>; checkpoint: Record<string, unknown>; trace_enabled: boolean; notify_turn_end?: boolean; context: Record<string, unknown>; preferences: Record<string, string>; roles: Record<string, Record<string, unknown>>; permission_mode: string; auto_authorize: boolean; cognitive_hints: string; guards: Record<string, unknown>; llm: { max_input_tokens?: number; max_tokens?: number }; knowledge_base_dir: string }>,
): Promise<{ ok: boolean; config?: ConfigPayload | null; error?: string }> {
  try {
    const r = await apiFetch('/api/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    })
    const data = await r.json()
    return { ok: !!data.ok, config: data.config ?? null, error: data.error }
  } catch (e) {
    return { ok: false, error: String(e) }
  }
}

export type PersonaMap = Record<string, string>

export async function fetchPersonas(): Promise<PersonaMap | null> {
  try {
    const r = await apiFetch('/api/personas')
    if (!r.ok) return null
    const data = await r.json()
    return (data?.personas ?? {}) as PersonaMap
  } catch {
    return null
  }
}

export async function savePersonas(
  personas: PersonaMap,
): Promise<{ ok: boolean; personas?: PersonaMap; error?: string }> {
  try {
    const r = await apiFetch('/api/personas', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ personas }),
    })
    const data = await r.json()
    return { ok: !!data.ok, personas: data.personas, error: data.error }
  } catch (e) {
    return { ok: false, error: String(e) }
  }
}

export async function saveConvPermissionMode(convId: string, mode: string): Promise<{ ok: boolean; error?: string }> {
  try {
    const r = await apiFetch(`/api/conversations/${encodeURIComponent(convId)}/permission-mode`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    })
    const data = await r.json()
    return { ok: !!data.ok, error: data.error }
  } catch (e) {
    return { ok: false, error: String(e) }
  }
}

                                                

export interface ProjectMemory {
  path: string
  exists: boolean
  content: string
  updated_at: string | null
}

export async function fetchProjectMemory(projectId?: string): Promise<ProjectMemory | null> {
  try {
    const q = projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''
    const r = await apiFetch(`/api/project-memory${q}`)
    if (!r.ok) return null
    return await r.json()
  } catch {
    return null
  }
}

export async function saveProjectMemory(
  content: string,
  projectId?: string,
): Promise<{ ok: boolean; path?: string; error?: string }> {
  try {
    const r = await apiFetch('/api/project-memory', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(projectId ? { content, project_id: projectId } : { content }),
    })
    const data = await r.json()
    return { ok: !!data.ok, path: data.path, error: data.error }
  } catch (e) {
    return { ok: false, error: String(e) }
  }
}

export async function fetchReconcile(convId: string): Promise<ReconcileStats | null> {
  try {
    const r = await apiFetch(`/api/stats?conv_id=${encodeURIComponent(convId)}`)
    if (!r.ok) return null
    const data = (await r.json()) as ReconcileStats | { error?: string } | null
                                                                       
                                                                          
                                                    
    if (!data || typeof data !== 'object' || 'error' in data) return null
    return data as ReconcileStats
  } catch {
    return null
  }
}
