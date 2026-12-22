// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiFetch } from '../api'
import {
  ensureBootstrapData,
  fetchConversations,
  fetchConversationsRaw,
  fetchProjects,
  fetchProjectsRaw,
  isBootstrapDone,
  resetBootstrapForTest,
  sessionStore,
} from '../store/session'

vi.mock('../api', () => ({
  apiFetch: vi.fn(),
}))

const ok = (body: unknown) => Promise.resolve({ ok: true, json: () => Promise.resolve(body) } as Response)
const down = () => Promise.reject(new Error('ECONNREFUSED'))

const cfgBody = {
  roles: {
    main: { name: '大哥', dot: '大', provider_id: 'deepseek', model: 'deepseek-chat', reasoning_effort: 'none' },
  },
  providers: [{ id: 'deepseek', api_format: 'chat_completions', models: [{ name: 'deepseek-chat' }] }],
  permission_mode: 'ask',
  scenes: { programming: { name: '编程', builtin: true } },
}
const projsBody = { projects: [{ id: 'p1', name: 'proj', workspace: 'w', scene: 'programming' }] }
const convsBody = {
  conversations: [{ id: 'c1', title: 'conv', skill: '', expertise: [], project_id: 'p1' }],
}

const FAST = { delayMs: 1, maxTries: 5, fastDelayMs: 1, fastTries: 2 }

beforeEach(() => {
  resetBootstrapForTest()
  sessionStore.set({
    conversations: [],
    projects: [],
    configRoles: {},
    cfgProviders: [],
    roleModels: {},
    roleEfforts: {},
    roleMeta: {},
    scenes: {},
    permissionMode: 'ask',
    conversationsLoading: false,
  })
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('ensureBootstrapData（后端延迟就绪自动加载）', () => {
  it('启动期失败后指数退避重试，后端就绪时自动补拉并填充 store', async () => {
    const mock = vi.mocked(apiFetch)
    const failCounts: Record<string, number> = { '/api/config': 2, '/api/projects': 3, '/api/conversations': 1 }
    mock.mockImplementation(((path: string) => {
      const left = failCounts[path] ?? 0
      if (left > 0) {
        failCounts[path] = left - 1
        return down()
      }
      if (path === '/api/config') return ok(cfgBody)
      if (path === '/api/projects') return ok(projsBody)
      if (path === '/api/conversations') return ok(convsBody)
      return Promise.reject(new Error(`unexpected path: ${path}`))
    }) as never)

    const done = await ensureBootstrapData(FAST)

    expect(done).toBe(true)
    expect(isBootstrapDone()).toBe(true)
    const s = sessionStore.get()
    expect(s.projects.map((p) => p.id)).toEqual(['p1'])
    expect(s.conversations.map((c) => c.id)).toEqual(['c1'])
    expect((s.configRoles.main as Record<string, unknown>)?.model).toBe('deepseek-chat')
    expect(s.roleModels.main).toBe('deepseek-chat') // 角色面板绑定生效
    expect(s.scenes.programming?.name).toBe('编程')
    expect(s.conversationsLoading).toBe(false)
  })

  it('bootstrapDone 后重复调用不再发请求（去重）', async () => {
    const mock = vi.mocked(apiFetch)
    mock.mockImplementation(((path: string) => {
      if (path === '/api/config') return ok(cfgBody)
      if (path === '/api/projects') return ok(projsBody)
      if (path === '/api/conversations') return ok(convsBody)
      return Promise.reject(new Error(`unexpected path: ${path}`))
    }) as never)

    await ensureBootstrapData(FAST)
    const callsAfterFirst = mock.mock.calls.length
    expect(await ensureBootstrapData(FAST)).toBe(true)
    expect(mock.mock.calls.length).toBe(callsAfterFirst)
  })

  it('并发调用共享同一 in-flight promise（不重复请求）', async () => {
    const mock = vi.mocked(apiFetch)
    mock.mockImplementation(((path: string) => {
      if (path === '/api/config') return ok(cfgBody)
      if (path === '/api/projects') return ok(projsBody)
      if (path === '/api/conversations') return ok(convsBody)
      return Promise.reject(new Error(`unexpected path: ${path}`))
    }) as never)

    const p1 = ensureBootstrapData(FAST)
    const p2 = ensureBootstrapData(FAST)
    expect(p2).toBe(p1)
    await Promise.all([p1, p2])
    expect(mock.mock.calls.length).toBe(3) // config + projects + conversations 各一次
  })

  it('重试耗尽仍失败时返回 false，不抛异常、loading 复位', async () => {
    const mock = vi.mocked(apiFetch)
    mock.mockImplementation((() => down()) as never)

    const done = await ensureBootstrapData({ delayMs: 1, maxTries: 2, fastDelayMs: 1, fastTries: 1 })
    expect(done).toBe(false)
    expect(isBootstrapDone()).toBe(false)
    expect(sessionStore.get().conversationsLoading).toBe(false)
  })
})

describe('Raw 拉取语义（null=失败，[]=成功但空）', () => {
  it('网络失败返回 null，包装版返回 []', async () => {
    vi.mocked(apiFetch).mockImplementation((() => down()) as never)
    expect(await fetchConversationsRaw()).toBeNull()
    expect(await fetchProjectsRaw()).toBeNull()
    expect(await fetchConversations()).toEqual([])
    expect(await fetchProjects()).toEqual([])
  })

  it('后端未就绪响应（200 + {error}，无列表字段）视为失败返回 null', async () => {
    vi.mocked(apiFetch).mockImplementation(((path: string) => {
      if (path === '/api/projects') return ok({ error: '后端未完成初始化' })
      return ok({ error: '后端未完成初始化' })
    }) as never)
    expect(await fetchConversationsRaw()).toBeNull()
    expect(await fetchProjectsRaw()).toBeNull()
  })

  it('成功但为空返回 []，且写入 store', async () => {
    vi.mocked(apiFetch).mockImplementation(((path: string) => {
      if (path === '/api/projects') return ok({ projects: [] })
      return ok({ conversations: [] })
    }) as never)
    expect(await fetchConversationsRaw()).toEqual([])
    expect(await fetchProjectsRaw()).toEqual([])
    expect(sessionStore.get().conversations).toEqual([])
    expect(sessionStore.get().projects).toEqual([])
  })
})
