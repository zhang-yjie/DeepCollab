                                      
                                                          
import { createStore, useStore } from './createStore'
import type { Mode, PlanStep, RoleKey } from '../types'

// per-conv planList 缓存：pipelineStore.planList 是全局单值（当前活动会话的
// 待办面板），切换会话时从缓存恢复目标会话的计划进度，避免被其他会话的事件
// 覆盖或清空后丢失。
const planListByConv = new Map<string, PlanStep[]>()

export function cachePlanListForConv(convId: string | undefined | null, planList: PlanStep[]): void {
  if (!convId) return
  planListByConv.set(convId, planList ?? [])
}

export function getCachedPlanListForConv(convId: string): PlanStep[] | undefined {
  return planListByConv.get(convId)
}

export interface RoleStateSnapshot {
  activeRole: RoleKey | null
  roleLocked: boolean
  collaborators: RoleKey[]
}

const roleStateByConv = new Map<string, RoleStateSnapshot>()

export function cacheRoleStateForConv(
  convId: string | undefined | null,
  s: RoleStateSnapshot,
): void {
  if (!convId) return
  roleStateByConv.set(convId, s)
}

export function getCachedRoleStateForConv(convId: string): RoleStateSnapshot | undefined {
  return roleStateByConv.get(convId)
}

// 事件归属判定：带 conversation_id 且非当前活动会话 → 不得写全局单值 UI 状态
export function isForeignConvEvent(
  evConvId: string | undefined | null,
  activeConvId: string | undefined | null,
): boolean {
  return !!evConvId && !!activeConvId && evConvId !== activeConvId
}

export interface PipelineState {
  mode: Mode | null
  needSplit: boolean
  activeRole: RoleKey | null
  roleLocked: boolean                                              // v3.82：@角色/set_role 显式锁定 → solo 模式
  collaborators: RoleKey[]
  lastModeReason: string                                                
  running: boolean                                                          
                                                                          
  confirm: {                                                           
    message: string
    requirementConfirm: string
    planList: PlanStep[]
    mode: Mode | null
    confirmType?: 'plan' | 'requirement'  // v3.26：requirement=需求确认（18 号：stage_plan/shape_switch 已退役）
  } | null
  planList: PlanStep[]                                       
}

export const pipelineStore = createStore<PipelineState>({
  mode: null,
  needSplit: false,
  activeRole: null,
  roleLocked: false,
  collaborators: [],
  lastModeReason: '',
  running: false,
  confirm: null,
  planList: [],                                                           
})

                                                                
                                                                            
                                                             
                                                                   
export function pipelineEventToStore(ev: {
  type: string
  conversation_id?: string
  mode?: Mode | null
  need_split?: boolean
  reason?: string
  active_role?: RoleKey | null
  role_locked?: boolean
  collaborators?: RoleKey[]
  message?: string
  requirement_confirm?: string
  plan_list?: PlanStep[]
  confirm_type?: 'plan' | 'requirement'
}) {
  switch (ev.type) {
    case 'mode_decided':
                                               
      pipelineStore.set({ mode: ev.mode ?? null, needSplit: ev.need_split ?? false, lastModeReason: ev.reason ?? '' })
      break
    case 'pipeline_progress':
                                                       
                                                       
      pipelineStore.set({
        ...(ev.mode != null ? { mode: ev.mode as Mode } : {}),
        needSplit: ev.need_split ?? false,
      })
      break
    case 'plan_emitted':
                                                           
                                                              
                                                 
      pipelineStore.set({
        ...(ev.mode != null ? { mode: ev.mode as Mode } : {}),
        planList: ev.plan_list ?? [],
      })
      cachePlanListForConv(ev.conversation_id, ev.plan_list ?? [])
      break
    case 'plan_confirm_request':
      // v3.77：弹框机制移除——不再设置 confirm（大哥不再请求用户确认）；仅保留 planList 展示
      pipelineStore.set({ planList: ev.plan_list ?? [] })
      cachePlanListForConv(ev.conversation_id, ev.plan_list ?? [])
      break
    case 'plan_confirmed':
                                                
      pipelineStore.set({ confirm: null })
      break
    case 'collaborators_changed':
      cacheRoleStateForConv(ev.conversation_id, {
        activeRole: ev.active_role ?? null,
        roleLocked: ev.role_locked ?? false,
        collaborators: ev.collaborators ?? [],
      })
      pipelineStore.set({
        activeRole: ev.active_role ?? null,
        roleLocked: ev.role_locked ?? false,
        collaborators: ev.collaborators ?? [],
      })
      break
    default:
      break
  }
}

export function usePipelineMode(): Mode | null {
  return useStore(pipelineStore, (s) => s.mode)
}

export function applyConvDetailPlan(convId: string, planList: PlanStep[] | undefined): void {
  if (!Array.isArray(planList) || planList.length === 0) return
  cachePlanListForConv(convId, planList)
  pipelineStore.set({ planList })
}
export function usePipelineNeedSplit(): boolean {
  return useStore(pipelineStore, (s) => s.needSplit)
}
export function usePipelineActiveRole(): RoleKey | null {
  return useStore(pipelineStore, (s) => s.activeRole)
}
export function usePipelineRoleLocked(): boolean {
  return useStore(pipelineStore, (s) => s.roleLocked)
}
export function usePipelineRunning(): boolean {
  return useStore(pipelineStore, (s) => s.running)
}
export function usePipelineModeReason(): string {
  return useStore(pipelineStore, (s) => s.lastModeReason)
}
export function usePipelineConfirm(): PipelineState['confirm'] {
  return useStore(pipelineStore, (s) => s.confirm)
}
export function usePipelinePlanList(): PipelineState['planList'] {
  return useStore(pipelineStore, (s) => s.planList)
}

                                                
                                         
export function resetPipelineForConv() {
  pipelineStore.set({
    mode: null,
    needSplit: false,
    activeRole: null,
    roleLocked: false,
    collaborators: [],
    lastModeReason: '',
    confirm: null,
    planList: [],
  })
}
