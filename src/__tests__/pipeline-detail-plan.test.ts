import { beforeEach, describe, expect, it } from 'vitest'
import {
  applyConvDetailPlan,
  cachePlanListForConv,
  getCachedPlanListForConv,
  pipelineStore,
} from '../store/pipeline'
import type { PlanStep } from '../types'

const step = (id: number, name: string): PlanStep => ({ id, step: name })

describe('applyConvDetailPlan 会话详情回填计划（空列表不覆盖）', () => {
  beforeEach(() => {
    pipelineStore.set({ planList: [] })
  })

  it('空数组 plan_list 不覆盖既有全局 planList，per-conv 缓存同步保留', () => {
    cachePlanListForConv('c1', [step(1, 'A'), step(2, 'B')])
    pipelineStore.set({ planList: [step(1, 'A'), step(2, 'B')] })
    applyConvDetailPlan('c1', [])
    expect(pipelineStore.get().planList).toHaveLength(2)
    expect(getCachedPlanListForConv('c1')).toHaveLength(2)
  })

  it('plan_list 缺省（undefined）同样不覆盖既有计划', () => {
    cachePlanListForConv('c2', [step(1, '旧计划')])
    pipelineStore.set({ planList: [step(1, '旧计划')] })
    applyConvDetailPlan('c2', undefined)
    expect(pipelineStore.get().planList).toHaveLength(1)
    expect(getCachedPlanListForConv('c2')).toEqual([step(1, '旧计划')])
  })

  it('非空 plan_list 正常覆盖全局 planList 并写入 per-conv 缓存', () => {
    applyConvDetailPlan('c3', [step(1, '新计划A'), step(2, '新计划B'), step(3, '新计划C')])
    expect(pipelineStore.get().planList).toHaveLength(3)
    expect(getCachedPlanListForConv('c3')).toHaveLength(3)
  })
})
