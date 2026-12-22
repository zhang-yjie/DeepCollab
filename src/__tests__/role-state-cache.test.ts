import { beforeEach, describe, expect, it } from 'vitest'
import {
  cacheRoleStateForConv,
  getCachedRoleStateForConv,
  pipelineEventToStore,
  pipelineStore,
  resetPipelineForConv,
} from '../store/pipeline'

describe('per-conv 角色状态缓存（切换会话激活角色恢复）', () => {
  beforeEach(() => {
    resetPipelineForConv()
  })

  it('collaborators_changed 事件写入 per-conv 缓存并可取回', () => {
    pipelineEventToStore({
      type: 'collaborators_changed',
      conversation_id: 't-role-1',
      active_role: 'expert',
      role_locked: true,
      collaborators: ['main', 'expert'],
    })
    expect(getCachedRoleStateForConv('t-role-1')).toEqual({
      activeRole: 'expert',
      roleLocked: true,
      collaborators: ['main', 'expert'],
    })
    expect(pipelineStore.get().activeRole).toBe('expert')
  })

  it('cacheRoleStateForConv/getCachedRoleStateForConv 基础读写', () => {
    cacheRoleStateForConv('t-role-2', { activeRole: 'worker', roleLocked: false, collaborators: [] })
    expect(getCachedRoleStateForConv('t-role-2')).toEqual({
      activeRole: 'worker',
      roleLocked: false,
      collaborators: [],
    })
  })

  it('无 conversation_id 的事件不写入 per-conv 缓存', () => {
    pipelineEventToStore({ type: 'collaborators_changed', active_role: 'main' })
    expect(getCachedRoleStateForConv('t-role-3')).toBeUndefined()
  })
})
