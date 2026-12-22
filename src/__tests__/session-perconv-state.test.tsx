// @vitest-environment jsdom
// v3.xx 回归：切换会话不再重置聊天输入框状态与协作面板状态（按会话独立保存，内存级）
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import App from '../App'
import { sessionStore } from '../store/session'

vi.mock('../api', () => ({
  apiFetch: vi.fn(async () => ({ ok: true, json: async () => ({}) })),
}))
vi.mock('../hooks/ws-manager', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  send: vi.fn(),
  getWsStatus: () => 'open',
  subscribeStatus: () => () => undefined,
  subscribeEvent: () => () => undefined,
}))

beforeAll(() => {
  ;(window as unknown as { electronAPI?: Record<string, unknown> }).electronAPI = {
    winIsMaximized: vi.fn(async () => false),
    onMaximizedChanged: vi.fn(() => () => undefined),
    winMinimize: vi.fn(),
    winMaximizeToggle: vi.fn(),
    winClose: vi.fn(),
    logToFile: vi.fn(),
  }
  Element.prototype.scrollTo = Element.prototype.scrollTo || vi.fn()
})

describe('协作面板状态按会话独立保存（v3.xx）', () => {
  beforeEach(() => {
    // 先清空当前会话，再重置面板状态缓存，避免订阅在重置 flowByConv 时误写
    sessionStore.set({ activeConvId: '' })
    sessionStore.set({ flowByConv: {}, flowCollapsed: false, flowTab: 'prop' })
  })

  afterEach(() => {
    cleanup()
  })

  it('切换会话：页签 + 折叠状态按会话保存并恢复', () => {
    sessionStore.set({ activeConvId: 'conv-A' })
    // 在 A 会话设置面板状态
    sessionStore.set({ flowCollapsed: true, flowTab: 'reconcile' })
    // 切到 B：A 的状态被保存，B 用默认值
    sessionStore.set({ activeConvId: 'conv-B' })
    expect(sessionStore.get().flowByConv['conv-A']).toEqual({ tab: 'reconcile', collapsed: true, roles: true })
    expect(sessionStore.get().flowCollapsed).toBe(false)
    expect(sessionStore.get().flowTab).toBe('prop')
    // B 会话自己设置状态
    sessionStore.set({ flowTab: 'reconcile' })
    // 切回 A：恢复 A 的页签 + 折叠
    sessionStore.set({ activeConvId: 'conv-A' })
    expect(sessionStore.get().flowCollapsed).toBe(true)
    expect(sessionStore.get().flowTab).toBe('reconcile')
  })

  it('角色板块折叠状态按会话独立保存', () => {
    sessionStore.set({ activeConvId: 'conv-A' })
    sessionStore.set({
      flowByConv: { ...sessionStore.get().flowByConv, 'conv-A': { tab: 'prop', collapsed: false, roles: false } },
    })
    sessionStore.set({ activeConvId: 'conv-B' })
    expect(sessionStore.get().flowByConv['conv-B']?.roles).toBeUndefined() // 未设置过 → 默认折叠(true)
  })
})

describe('聊天输入框草稿按会话独立保存（v3.xx）', () => {
  beforeEach(() => {
    act(() => {
      sessionStore.set({ activeConvId: '' })
      sessionStore.set({ flowByConv: {}, flowCollapsed: false, flowTab: 'prop' })
      sessionStore.set({ activeConvId: 'conv-A' })
    })
  })

  afterEach(() => {
    cleanup()
  })

  function getTextarea(): HTMLTextAreaElement {
    return screen.getByLabelText('消息输入') as HTMLTextAreaElement
  }

  it('在 A 会话输入草稿 → 切到 B 输入框为空 → 切回 A 恢复草稿', () => {
    render(<App />)
    fireEvent.change(getTextarea(), { target: { value: '草稿-A' } })
    expect(getTextarea().value).toBe('草稿-A')

    // 切到 B：输入框应为空（B 无草稿）
    act(() => sessionStore.set({ activeConvId: 'conv-B' }))
    expect(getTextarea().value).toBe('')

    // 在 B 输入另一段草稿
    fireEvent.change(getTextarea(), { target: { value: '草稿-B' } })
    expect(getTextarea().value).toBe('草稿-B')

    // 切回 A：恢复 A 的草稿
    act(() => sessionStore.set({ activeConvId: 'conv-A' }))
    expect(getTextarea().value).toBe('草稿-A')

    // 再切到 B：恢复 B 的草稿
    act(() => sessionStore.set({ activeConvId: 'conv-B' }))
    expect(getTextarea().value).toBe('草稿-B')
  })
})
