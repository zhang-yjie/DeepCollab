                                                      
                                                               
                                                     
import { describe, expect, it, beforeEach } from 'vitest'
import { sessionStore, syncRoleModels } from '../store/session'

describe('syncRoleModels（config roles → 视图 roleModels）', () => {
  beforeEach(() => {
    sessionStore.set({ roleModels: {}, configRoles: {}, rolePrefsByConv: {}, activeRolePrefs: {}, activeConvId: '' })
  })

  it('提取各角色绑定的 model', () => {
    syncRoleModels({
      main: { name: '大哥', provider_id: 'deepseek', model: 'deepseek-v4' },
      worker: { name: '牛马', provider_id: 'glm', model: 'glm-5' },
    })
    expect(sessionStore.get().roleModels.main).toBe('deepseek-v4')
    expect(sessionStore.get().roleModels.worker).toBe('glm-5')
  })

  it('model 缺失时回退 provider_id', () => {
    syncRoleModels({ inspector: { name: '评审员', provider_id: 'deepseek' } })
    expect(sessionStore.get().roleModels.inspector).toBe('deepseek')
  })

  it('空 roles / undefined 时清空视图', () => {
    syncRoleModels({})
    expect(sessionStore.get().roleModels).toEqual({})
    syncRoleModels(undefined)
    expect(sessionStore.get().roleModels).toEqual({})
  })

  it('角色未配置 model/provider 时回落 deepseek 默认显示', () => {
    syncRoleModels({ main: { model: '' } })
    expect(sessionStore.get().roleModels.main).toBe('deepseek')
  })
})
