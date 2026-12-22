// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, waitFor } from '@testing-library/react'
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

beforeEach(() => {
  localStorage.clear()
  act(() => {
    sessionStore.set({ sidebarCollapsed: false, activeConvId: '' })
  })
})

afterEach(() => {
  cleanup()
})

const sidebarEl = () => document.querySelector('aside.sidebar') as HTMLElement | null

describe('侧栏折叠快捷键', () => {
  it('Ctrl+B 折叠侧栏并写入本地存储，再按一次展开', async () => {
    render(<App />)
    await waitFor(() => expect(sidebarEl()).not.toBeNull())
    expect(sidebarEl()!.className).not.toContain('collapsed')

    fireEvent.keyDown(window, { key: 'b', ctrlKey: true })
    await waitFor(() => expect(sessionStore.get().sidebarCollapsed).toBe(true))
    expect(sidebarEl()!.className).toContain('collapsed')
    expect(localStorage.getItem('dc-sidebar-collapsed')).toBe('1')

    fireEvent.keyDown(window, { key: 'b', ctrlKey: true })
    await waitFor(() => expect(sessionStore.get().sidebarCollapsed).toBe(false))
    expect(sidebarEl()!.className).not.toContain('collapsed')
    expect(localStorage.getItem('dc-sidebar-collapsed')).toBe('0')
  })

  it('Meta+B 已大写字母 B 同样触发切换', async () => {
    render(<App />)
    await waitFor(() => expect(sidebarEl()).not.toBeNull())

    fireEvent.keyDown(window, { key: 'B', metaKey: true })
    await waitFor(() => expect(sessionStore.get().sidebarCollapsed).toBe(true))
    expect(localStorage.getItem('dc-sidebar-collapsed')).toBe('1')
  })

  it('未按修饰键的 b 不触发折叠', async () => {
    render(<App />)
    await waitFor(() => expect(sidebarEl()).not.toBeNull())

    fireEvent.keyDown(window, { key: 'b' })
    expect(sessionStore.get().sidebarCollapsed).toBe(false)
    expect(localStorage.getItem('dc-sidebar-collapsed')).toBeNull()
  })

  it('折叠后点击侧栏展开按钮可恢复展开', async () => {
    render(<App />)
    await waitFor(() => expect(sidebarEl()).not.toBeNull())
    fireEvent.keyDown(window, { key: 'b', ctrlKey: true })
    await waitFor(() => expect(sessionStore.get().sidebarCollapsed).toBe(true))

    const btn = document.querySelector('.sb-collapsed .sb-collapse-toggle') as HTMLElement | null
    expect(btn).not.toBeNull()
    fireEvent.click(btn!)
    await waitFor(() => expect(sessionStore.get().sidebarCollapsed).toBe(false))
    expect(localStorage.getItem('dc-sidebar-collapsed')).toBe('0')
  })
})
