// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { applyThemePref, readThemePref } from '../store/session'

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

const setNativeTheme = vi.fn()
const api = window as unknown as { electronAPI?: Record<string, unknown> }

beforeEach(() => {
  setNativeTheme.mockReset()
  api.electronAPI = { setNativeTheme }
  document.documentElement.removeAttribute('data-theme')
})

afterEach(() => {
  delete api.electronAPI
})

describe('皮肤切换同步原生主题（原生下拉/弹层跟随明暗）', () => {
  it('浅色皮肤同步 light', () => {
    applyThemePref('light')
    expect(setNativeTheme).toHaveBeenCalledWith('light')
    expect(document.documentElement.dataset.theme).toBe('light')
    expect(readThemePref()).toBe('light')
  })

  it('深色皮肤同步 dark', () => {
    applyThemePref('dark')
    expect(setNativeTheme).toHaveBeenCalledWith('dark')
    expect(document.documentElement.dataset.theme).toBe('dark')
  })

  it('自动皮肤同步 dark（页面本身按深色渲染）且不留 data-theme', () => {
    document.documentElement.dataset.theme = 'light'
    applyThemePref('auto')
    expect(setNativeTheme).toHaveBeenCalledWith('dark')
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false)
  })

  it('无 Electron 桥（纯浏览器）时不抛错且主题仍生效', () => {
    delete api.electronAPI
    expect(() => applyThemePref('light')).not.toThrow()
    expect(document.documentElement.dataset.theme).toBe('light')
  })
})
