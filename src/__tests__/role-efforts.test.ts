// @vitest-environment jsdom
                                      
                                                 
                                               
                                 
import { describe, expect, it, beforeEach, vi } from 'vitest'
import {
  applyRolePrefs,
  composeRoleViews,
  resetRolePrefsForNewConv,
  sessionStore,
  setRoleEffort,
  setRolePref,
  syncRoleEfforts,
  syncRoleMeta,
} from '../store/session'

                                 
const putBodies: Array<{ conv: string; overrides: Record<string, unknown> }> = []
const serverOverrides: Record<string, Record<string, unknown>> = {}
// 可控失败/挂起：模拟 GET role-overrides 失败与晚到的在途请求
const failGetConvs = new Set<string>()
const blockedConvs = new Set<string>()
const pendingGetResolvers: Record<string, Array<() => void>> = {}
vi.mock('../api', () => ({
  apiFetch: vi.fn(async (path: string, init?: RequestInit) => {
    const url = String(path)
    const m = url.match(/^\/api\/conversations\/([^/]+)\/role-overrides$/)
    if (m) {
      const conv = decodeURIComponent(m[1])
      if (init?.method === 'PUT' && init.body) {
        const body = JSON.parse(String(init.body))
        putBodies.push({ conv, overrides: body.overrides ?? {} })
        serverOverrides[conv] = body.overrides ?? {}
      }
      if (blockedConvs.has(conv)) {
        await new Promise<void>((resolve) => {
          if (!pendingGetResolvers[conv]) pendingGetResolvers[conv] = []
          pendingGetResolvers[conv].push(resolve)
        })
      }
      if (failGetConvs.has(conv)) {
        return { ok: false, json: async () => ({ ok: false }) } as Response
      }
      return {
        ok: true,
        json: async () => ({ ok: true, overrides: serverOverrides[conv] ?? {} }),
      } as Response
    }
    return { ok: false, json: async () => ({}) } as Response
  }),
}))

const CONFIG_ROLES = {
  main: { provider_id: 'deepseek', model: 'deepseek-v4-flash', reasoning_effort: 'high' },
  worker: { provider_id: 'deepseek', model: 'deepseek-v4-flash', reasoning_effort: '' },
  inspector: {},
}

describe('syncRoleEfforts（基底同步 + 视图合成）', () => {
  beforeEach(() => {
    sessionStore.set({
      roleEfforts: {},
      roleModels: {},
      roleMeta: {},
      configRoles: {},
      cfgProviders: [],
      rolePrefsByConv: {},
      activeRolePrefs: {},
      activeConvId: '',
    })
    putBodies.length = 0
    Object.keys(serverOverrides).forEach((k) => delete serverOverrides[k])
    localStorage.clear()
  })

  it('config 合法档位继承；未配置/空档位 → none（关闭思考）；视图随基底更新', () => {
    syncRoleEfforts(CONFIG_ROLES)
    expect(sessionStore.get().roleEfforts.main).toBe('high')
    expect(sessionStore.get().roleEfforts.worker).toBe('none')
    expect(sessionStore.get().roleEfforts.inspector).toBe('none')
  })

  it('旧 localStorage 手动档位退役：残留键被清理，不再作为权威', () => {
    localStorage.setItem('dc-thinking-effort-main', 'max')
    syncRoleEfforts(CONFIG_ROLES)
    expect(sessionStore.get().roleEfforts.main).toBe('high') // config，非 localStorage
    expect(localStorage.getItem('dc-thinking-effort-main')).toBeNull()
    expect(localStorage.getItem('dc-thinking-effort')).toBeNull()
  })

  it('设置改动（重开 sync）只更新基底：已有会话覆盖不受影响', () => {
    syncRoleEfforts(CONFIG_ROLES)
                         
    sessionStore.set({ activeRolePrefs: { main: { reasoning_effort: 'low' } } })
    composeRoleViews()
    expect(sessionStore.get().roleEfforts.main).toBe('low')
                                       
    syncRoleEfforts({ ...CONFIG_ROLES, main: { ...CONFIG_ROLES.main, reasoning_effort: 'max' } })
    expect(sessionStore.get().roleEfforts.main).toBe('low')
  })
})

describe('setRoleEffort / setRolePref（当前会话覆盖）', () => {
  beforeEach(() => {
    sessionStore.set({
      roleEfforts: {},
      roleModels: {},
      roleMeta: {},
      configRoles: CONFIG_ROLES,
      cfgProviders: [{ id: 'deepseek', api_format: 'chat_completions' }],
      rolePrefsByConv: {},
      activeRolePrefs: {},
      activeConvId: '',
    })
    putBodies.length = 0
  })

  it('无活跃会话：只更新覆盖与视图，不落库', () => {
    setRoleEffort('expert', 'max')
    expect(sessionStore.get().activeRolePrefs.expert).toEqual({ reasoning_effort: 'max' })
    expect(sessionStore.get().roleEfforts.expert).toBe('max')
    expect(putBodies.length).toBe(0)
  })

  it('有活跃会话：覆盖优先于 config，档位非法值清除', () => {
    sessionStore.set({ activeConvId: 'conv-a' })
    setRoleEffort('main', 'low')
    expect(sessionStore.get().roleEfforts.main).toBe('low')
    expect(sessionStore.get().rolePrefsByConv['conv-a'].main).toEqual({ reasoning_effort: 'low' })
                   
    setRolePref('main', { provider_id: 'opencode-go', model: 'glm-5.2' })
    expect(sessionStore.get().roleEfforts.main).toBe('low')
    expect(sessionStore.get().roleModels.main).toBe('glm-5.2')
    expect(sessionStore.get().roleMeta.main.provider_id).toBe('opencode-go')
                                   
    setRoleEffort('main', 'bogus')
    expect(sessionStore.get().roleEfforts.main).toBe('high')
  })

  it('模型覆盖回落：config 无 model → provider_id', () => {
    sessionStore.set({ activeConvId: 'conv-a' })
    setRolePref('worker', { model: 'm2' })
    expect(sessionStore.get().roleModels.worker).toBe('m2')
  })
})

describe('applyRolePrefs（切换会话加载）', () => {
  beforeEach(() => {
    sessionStore.set({
      roleEfforts: {},
      roleModels: {},
      roleMeta: {},
      configRoles: CONFIG_ROLES,
      cfgProviders: [{ id: 'deepseek', api_format: 'chat_completions' }],
      rolePrefsByConv: {},
      activeRolePrefs: {},
      activeConvId: 'conv-a',
    })
    putBodies.length = 0
    Object.keys(serverOverrides).forEach((k) => delete serverOverrides[k])
    failGetConvs.clear()
    blockedConvs.clear()
    Object.keys(pendingGetResolvers).forEach((k) => delete pendingGetResolvers[k])
  })

  it('无覆盖会话：自动用 config 快照绑定（重开会话生效）+ 视图 = config', async () => {
    await applyRolePrefs('conv-a')
                  
    expect(
      putBodies.some((b) => (b.overrides.main as { reasoning_effort?: string } | undefined)?.reasoning_effort === 'high'),
    ).toBe(true)
                    
    expect(sessionStore.get().roleEfforts.main).toBe('high')
    expect(sessionStore.get().roleModels.main).toBe('deepseek-v4-flash')
                      
    await applyRolePrefs('conv-a')
    const puts = putBodies.filter((b) => b.conv === 'conv-a').length
    expect(puts).toBe(1)
  })

  it('有覆盖会话：恢复该会话自己的档位/模型', async () => {
    serverOverrides['conv-a'] = {
      main: { provider_id: 'opencode-go', model: 'glm-5.2', reasoning_effort: 'max' },
      worker: { reasoning_effort: 'low' },
    }
    await applyRolePrefs('conv-a')
    expect(sessionStore.get().roleEfforts.main).toBe('max')
    expect(sessionStore.get().roleModels.main).toBe('glm-5.2')
    expect(sessionStore.get().roleMeta.main.provider_id).toBe('opencode-go')
    expect(sessionStore.get().roleEfforts.worker).toBe('low')
    expect(putBodies.length).toBe(0)           
  })

  it('竞态防护：加载期间切换会话 → 只更新缓存不覆盖视图', async () => {
    serverOverrides['conv-a'] = { main: { reasoning_effort: 'none' } }
    const p = applyRolePrefs('conv-a')
    sessionStore.set({ activeConvId: 'conv-b' })
    await p
    expect(sessionStore.get().activeRolePrefs).toEqual({})                         
    expect(sessionStore.get().rolePrefsByConv['conv-a'].main).toEqual({ reasoning_effort: 'none' })
  })

  it('失败路径守卫：activeConvId 已切到 conv-b 后，conv-a 请求失败不清空视图不污染模型配置', async () => {
    // 预置：conv-b 已应用非空覆盖（视图/模型配置均来自 conv-b）
    sessionStore.set({ activeConvId: 'conv-b' })
    serverOverrides['conv-b'] = { main: { provider_id: 'deepseek', model: 'glm-5.2', reasoning_effort: 'low' } }
    await applyRolePrefs('conv-b')
    expect(sessionStore.get().roleEfforts.main).toBe('low')
    expect(sessionStore.get().roleModels.main).toBe('glm-5.2')

    // conv-a 的 role-overrides 请求失败返回（ok:false）
    failGetConvs.add('conv-a')
    await applyRolePrefs('conv-a')

    // activeRolePrefs 未被清空，仍是 conv-b 的配置；模型视图未被污染
    expect(sessionStore.get().activeConvId).toBe('conv-b')
    expect(sessionStore.get().activeRolePrefs).toEqual({
      main: { provider_id: 'deepseek', model: 'glm-5.2', reasoning_effort: 'low' },
    })
    expect(sessionStore.get().roleEfforts.main).toBe('low')
    expect(sessionStore.get().roleModels.main).toBe('glm-5.2')
    // 失败请求不写入 conv-a 缓存
    expect(sessionStore.get().rolePrefsByConv['conv-a']).toBeUndefined()
  })

  it('序号竞态：A 晚到时全局视图只反映最后一次切换（B），per-conv 缓存各自正确', async () => {
    sessionStore.set({ activeConvId: 'conv-b' })
    serverOverrides['conv-b'] = { main: { provider_id: 'deepseek', model: 'glm-b', reasoning_effort: 'low' } }

    // conv-a 的 GET 挂起不返回（在途请求）
    blockedConvs.add('conv-a')
    const p1 = applyRolePrefs('conv-a')
    // B 立即返回非空覆盖，完成最后一次切换
    await applyRolePrefs('conv-b')
    expect(sessionStore.get().roleEfforts.main).toBe('low')
    expect(sessionStore.get().roleModels.main).toBe('glm-b')

    // 释放 conv-a 的挂起请求（携带 conv-a 自己的覆盖数据，晚到）
    serverOverrides['conv-a'] = { main: { provider_id: 'deepseek', model: 'glm-a', reasoning_effort: 'max' } }
    blockedConvs.delete('conv-a')
    const resolvers = pendingGetResolvers['conv-a'] ?? []
    resolvers.forEach((r) => r())
    await p1

    // 全局 activeRolePrefs/roleEfforts/roleModels 仍是 conv-b 的配置，未被晚到的 conv-a 覆盖
    expect(sessionStore.get().activeRolePrefs).toEqual({
      main: { provider_id: 'deepseek', model: 'glm-b', reasoning_effort: 'low' },
    })
    expect(sessionStore.get().roleEfforts.main).toBe('low')
    expect(sessionStore.get().roleModels.main).toBe('glm-b')
    // per-conv 缓存：conv-b 正常缓存；conv-a 过期请求被序号守卫整体丢弃，不写缓存
    expect(sessionStore.get().rolePrefsByConv['conv-b']).toEqual({
      main: { provider_id: 'deepseek', model: 'glm-b', reasoning_effort: 'low' },
    })
    expect(sessionStore.get().rolePrefsByConv['conv-a']).toBeUndefined()
  })
})

describe('resetRolePrefsForNewConv（新建会话快照绑定）', () => {
  beforeEach(() => {
    sessionStore.set({
      roleEfforts: {},
      roleModels: {},
      roleMeta: {},
      configRoles: CONFIG_ROLES,
      cfgProviders: [{ id: 'deepseek', api_format: 'chat_completions' }],
      rolePrefsByConv: {},
      activeRolePrefs: {},
      activeConvId: 'conv-new',
    })
    putBodies.length = 0
  })

  it('config 快照绑定到新会话 + PUT 持久化', () => {
    resetRolePrefsForNewConv('conv-new')
    const snap = sessionStore.get().rolePrefsByConv['conv-new']
    expect(snap.main).toEqual({ provider_id: 'deepseek', model: 'deepseek-v4-flash', reasoning_effort: 'high' })
    expect(snap.worker).toEqual({ provider_id: 'deepseek', model: 'deepseek-v4-flash' }) // 空档位不写
    expect(sessionStore.get().roleEfforts.main).toBe('high')
    expect(putBodies.some((b) => b.conv === 'conv-new')).toBe(true)
  })

  it('config 基底未就绪（fetchConfig 未完成）→ 不写库不缓存（不崩溃）', () => {
    sessionStore.set({ configRoles: {} })
    resetRolePrefsForNewConv('conv-new')
    expect(sessionStore.get().rolePrefsByConv['conv-new']).toBeUndefined()
    expect(sessionStore.get().roleEfforts).toEqual({})
    expect(putBodies.length).toBe(0)
  })
})

describe('syncRoleMeta（providers 基底 + 视图合成）', () => {
  beforeEach(() => {
    sessionStore.set({
      roleEfforts: {},
      roleModels: {},
      roleMeta: {},
      configRoles: {},
      cfgProviders: [],
      rolePrefsByConv: {},
      activeRolePrefs: {},
      activeConvId: '',
    })
  })

  it('映射 provider/model/api_format；未配置回落 deepseek/chat_completions', () => {
    syncRoleMeta({
      roles: {
        main: { provider_id: 'opencode-go', model: 'glm-5.2' },
        worker: { model: 'deepseek-v4-flash' },
      },
      providers: [{ id: 'opencode-go', api_format: 'chat_completions' }],
    })
    expect(sessionStore.get().roleMeta.main).toEqual({
      provider_id: 'opencode-go',
      model: 'glm-5.2',
      api_format: 'chat_completions',
    })
    expect(sessionStore.get().roleMeta.worker).toEqual({
      provider_id: 'deepseek',
      model: 'deepseek-v4-flash',
      api_format: 'chat_completions',
    })
                               
    expect(sessionStore.get().cfgProviders).toEqual([{ id: 'opencode-go', api_format: 'chat_completions' }])
  })

  it('providers 缺失/空 roles → 空元数据（不崩溃）', () => {
    syncRoleMeta(undefined)
    expect(sessionStore.get().roleMeta).toEqual({})
    syncRoleMeta({})
    expect(sessionStore.get().roleMeta).toEqual({})
  })

  it('模型带 thinking_map → meta 带上（供 availableEfforts 按配置出档位）', () => {
    syncRoleMeta({
      roles: { main: { provider_id: 'mimo', model: 'mimo-v2.6-flash' } },
      providers: [{
        id: 'mimo',
        api_format: 'chat_completions',
        models: [{ name: 'mimo-v2.6-flash', thinking_map: { none: {}, max: {} } }],
      }],
    })
    expect(sessionStore.get().roleMeta.main.thinking_map).toEqual({ none: {}, max: {} })
  })
})
