                                                         
                                                     
                                      
import { describe, expect, it, beforeEach } from 'vitest'
import { pipelineEventToStore, pipelineStore } from '../store/pipeline'

beforeEach(() => {
  pipelineStore.set({ mode: 'collab', planList: [], confirm: null, running: false })
})

describe('pipelineEventToStore plan_emitted（v3.60 待办清单修复）', () => {
  it('plan_emitted 携带 plan_list → 待办清单更新（此前被忽略恒空）', () => {
    pipelineEventToStore({
      type: 'plan_emitted',
      plan_list: [
        { id: 1, step: '分析需求', verifiable: '' },
        { id: 2, step: '实现功能', verifiable: '' },
      ],
    })
    expect(pipelineStore.get().planList).toHaveLength(2)
    expect(pipelineStore.get().planList[0].step).toBe('分析需求')
  })

  it('plan_emitted 不带 mode → mode 保留旧值（不再被清成 null）', () => {
    pipelineEventToStore({ type: 'plan_emitted', plan_list: [{ id: 1, step: 'x' }] })
    expect(pipelineStore.get().mode).toBe('collab')
  })

  it('plan_emitted 带 mode → mode 同步更新', () => {
    pipelineEventToStore({ type: 'plan_emitted', mode: 'plan', plan_list: [] })
    expect(pipelineStore.get().mode).toBe('plan')
  })

  it('v3.65：plan_list 项透传 done/result（步骤完成态，step_done 工具标记）', () => {
    pipelineEventToStore({
      type: 'plan_emitted',
      plan_list: [
        { id: 1, step: '分析', done: true, result: '完成' },
        { id: 2, step: '实现' },
      ],
    })
    const [s1, s2] = pipelineStore.get().planList
    expect(s1.done).toBe(true)
    expect(s1.result).toBe('完成')
    expect(s2.done).toBeFalsy()
  })
})
