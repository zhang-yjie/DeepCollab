// @vitest-environment jsdom
                                                              
                                                             
import { afterEach, beforeEach, beforeAll, describe, expect, it, vi } from 'vitest'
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

beforeEach(() => {
  act(() => {
    sessionStore.set({ activeConvId: 'conv-at-kbd' })
  })
})

afterEach(() => {
  cleanup()
})

function getTextarea(): HTMLTextAreaElement {
  return screen.getByLabelText('消息输入') as HTMLTextAreaElement
}

function getMenuItems(): HTMLElement[] {
  return Array.from(document.querySelectorAll('.at-menu-item')) as HTMLElement[]
}

function activeName(): string | null {
  const el = document.querySelector('.at-menu-item.active')
  return el ? (el.querySelector('.atm-name')?.textContent ?? null) : null
}

describe('@角色 下拉键盘导航（v3.73）', () => {
  it('输入 @ 弹出菜单：ArrowDown/ArrowUp 移动高亮，Enter 选中', () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '@' } })
    expect(document.querySelector('.at-menu')).toBeTruthy()
    expect(activeName()).toBe('大哥') // 默认首项

    fireEvent.keyDown(ta, { key: 'ArrowDown' })
    expect(activeName()).toBe('专家')

    fireEvent.keyDown(ta, { key: 'ArrowDown' })
    expect(activeName()).toBe('牛马')

    fireEvent.keyDown(ta, { key: 'ArrowUp' })
    expect(activeName()).toBe('专家')

    fireEvent.keyDown(ta, { key: 'Enter' })
    expect((ta as HTMLTextAreaElement).value).toBe('@专家 ') // 选中插入角色 + 空格
    expect(document.querySelector('.at-menu')).toBeFalsy() // 菜单关闭
  })

  it('Tab 选中当前高亮项；Escape 关闭菜单不选中', () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '@' } })
    fireEvent.keyDown(ta, { key: 'ArrowDown' }) // 高亮 → 专家
    fireEvent.keyDown(ta, { key: 'Tab' })
    expect(ta.value).toBe('@专家 ')

    fireEvent.change(ta, { target: { value: '@评' } })
    expect(document.querySelector('.at-menu')).toBeTruthy()
    fireEvent.keyDown(ta, { key: 'Escape' })
    expect(document.querySelector('.at-menu')).toBeFalsy()
    expect(ta.value).toBe('@评') // 输入保持原样
  })

  it('过滤后列表也支持键盘导航（@专 → 专家）', () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '@专' } })
    const items = getMenuItems()
    expect(items).toHaveLength(1)        
    expect(activeName()).toBe('专家')
    fireEvent.keyDown(ta, { key: 'Enter' })
    expect(ta.value).toBe('@专家 ')
  })

  it('无匹配时 Enter 不误选角色（走正常发送语义）', () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '@不存在' } })
    expect(document.querySelector('.at-menu-empty')).toBeTruthy()
    fireEvent.keyDown(ta, { key: 'Enter' })
                                           
    expect(document.querySelector('.at-menu')).toBeFalsy()
    expect(ta.value).toBe('')
  })
})
