import { describe, expect, it } from 'vitest'
import {
  cachePlanListForConv,
  getCachedPlanListForConv,
  isForeignConvEvent,
  pipelineEventToStore,
} from '../store/pipeline'
import type { PlanStep } from '../types'

const step = (id: number, name: string): PlanStep => ({ id, step: name })

describe('per-conv planList 缓存（会话切换恢复计划面板）', () => {
  it('写入后按 convId 读回，不同会话互不串扰', () => {
    cachePlanListForConv('c1', [step(1, 'A 步骤')])
    cachePlanListForConv('c2', [step(1, 'B 步骤'), step(2, 'B 步骤2')])
    expect(getCachedPlanListForConv('c1')).toEqual([step(1, 'A 步骤')])
    expect(getCachedPlanListForConv('c2')).toHaveLength(2)
    expect(getCachedPlanListForConv('c3')).toBeUndefined()
  })

  it('同会话重复写入覆盖旧缓存；空 convId 不写缓存', () => {
    cachePlanListForConv('c1', [step(1, '旧计划')])
    cachePlanListForConv('c1', [])
    expect(getCachedPlanListForConv('c1')).toEqual([])
    cachePlanListForConv('', [step(1, 'x')])
    cachePlanListForConv(null, [step(1, 'x')])
    expect(getCachedPlanListForConv('')).toBeUndefined()
  })
})

describe('isForeignConvEvent 事件归属判定', () => {
  it('无事件 convId → 不视为 foreign（老事件/全局事件放行）', () => {
    expect(isForeignConvEvent(undefined, 'c1')).toBe(false)
    expect(isForeignConvEvent(null, 'c1')).toBe(false)
    expect(isForeignConvEvent('', 'c1')).toBe(false)
  })

  it('无活动会话 → 不视为 foreign（首启竞态放行）', () => {
    expect(isForeignConvEvent('c1', null)).toBe(false)
    expect(isForeignConvEvent('c1', undefined)).toBe(false)
  })

  it('相同 convId → 非 foreign；不同 convId → foreign', () => {
    expect(isForeignConvEvent('c1', 'c1')).toBe(false)
    expect(isForeignConvEvent('c1', 'c2')).toBe(true)
  })
})

describe('pipelineEventToStore 带 conversation_id 同步缓存', () => {
  it('plan_emitted 带 convId → 全局 planList 更新且写入 per-conv 缓存', () => {
    pipelineEventToStore({ type: 'plan_emitted', conversation_id: 'c9', plan_list: [step(1, '计划9')] })
    expect(getCachedPlanListForConv('c9')).toEqual([step(1, '计划9')])
  })

  it('plan_confirm_request 带 convId → 同样写入缓存（切走再切回可恢复）', () => {
    pipelineEventToStore({ type: 'plan_confirm_request', conversation_id: 'c8', plan_list: [step(1, '确认计划')] })
    expect(getCachedPlanListForConv('c8')).toEqual([step(1, '确认计划')])
  })

  it('plan_emitted 不带 convId → 只更新全局，不污染任何会话缓存', () => {
    pipelineEventToStore({ type: 'plan_emitted', plan_list: [step(1, '无归属')] })
    expect(getCachedPlanListForConv('')).toBeUndefined()
    expect(getCachedPlanListForConv('c-nope')).toBeUndefined()
  })
})
