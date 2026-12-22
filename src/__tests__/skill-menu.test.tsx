// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from '../App'
import { sessionStore } from '../store/session'

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }))

vi.mock('../api', () => ({ apiFetch: apiFetchMock }))
vi.mock('../hooks/ws-manager', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  send: vi.fn(),
  getWsStatus: () => 'open',
  subscribeStatus: () => () => undefined,
  subscribeEvent: () => () => undefined,
}))

const SKILLS = [
  { id: 'experience-summary', name: '经验总结', version: '1.0', kind: 'state_machine', origin: 'builtin', disabled: false, active_instances: 0, triggers: ['/exp'], description: '沉淀经验' },
  { id: 'collaboration-workflow', name: '协作分工', version: '1.0', kind: 'flow', origin: 'builtin', disabled: false, active_instances: 0, triggers: ['/协作分工'], description: '协作流程' },
  { id: 'no-trigger', name: '无触发词技能', version: '1.0', kind: 'flow', origin: 'user', disabled: false, active_instances: 0, triggers: [], description: '空触发词' },
  { id: 'disabled-skill', name: '已禁用技能', version: '1.0', kind: 'flow', origin: 'user', disabled: true, active_instances: 0, triggers: ['/off'], description: '禁用态' },
]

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
  apiFetchMock.mockReset()
  apiFetchMock.mockImplementation(async (path: string) => {
    if (String(path).includes('/api/skills')) {
      return { ok: true, json: async () => ({ ok: true, skills: SKILLS, load_errors: [] }) }
    }
    return { ok: true, json: async () => ({}) }
  })
  act(() => {
    sessionStore.set({ activeConvId: 'conv-skill-menu' })
  })
})

afterEach(() => {
  cleanup()
})

function getTextarea(): HTMLTextAreaElement {
  return screen.getByLabelText('消息输入') as HTMLTextAreaElement
}

function getMenuItems(): HTMLElement[] {
  return Array.from(document.querySelectorAll('.skill-menu .at-menu-item')) as HTMLElement[]
}

function activeName(): string | null {
  const el = document.querySelector('.skill-menu .at-menu-item.active')
  return el ? (el.querySelector('.atm-name')?.textContent ?? null) : null
}

describe('输入框首字符 / 技能下拉', () => {
  it('输入 / 弹出技能列表：只列未禁用且有触发词的技能', async () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '/' } })
    await waitFor(() => expect(getMenuItems()).toHaveLength(2))
    const names = getMenuItems().map((el) => el.querySelector('.atm-name')?.textContent)
    expect(names).toEqual(['经验总结', '协作分工'])
    expect(document.querySelector('.skill-menu')).toBeTruthy()
    expect(activeName()).toBe('经验总结')
  })

  it('/e 过滤后 Enter 选中，输入框填入触发词加空格', async () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '/' } })
    await waitFor(() => expect(getMenuItems()).toHaveLength(2))
    fireEvent.change(ta, { target: { value: '/e' } })
    expect(getMenuItems()).toHaveLength(1)
    fireEvent.keyDown(ta, { key: 'Enter' })
    expect(ta.value).toBe('/exp ')
    expect(document.querySelector('.skill-menu')).toBeFalsy()
  })

  it('ArrowDown 移动高亮，Tab 选中', async () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '/' } })
    await waitFor(() => expect(getMenuItems()).toHaveLength(2))
    fireEvent.keyDown(ta, { key: 'ArrowDown' })
    expect(activeName()).toBe('协作分工')
    fireEvent.keyDown(ta, { key: 'ArrowUp' })
    fireEvent.keyDown(ta, { key: 'ArrowDown' })
    fireEvent.keyDown(ta, { key: 'Tab' })
    expect(ta.value).toBe('/协作分工 ')
  })

  it('Escape 关闭菜单但保留输入', async () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '/' } })
    await waitFor(() => expect(getMenuItems()).toHaveLength(2))
    fireEvent.keyDown(ta, { key: 'Escape' })
    expect(document.querySelector('.skill-menu')).toBeFalsy()
    expect(ta.value).toBe('/')
  })

  it('触发词后输入空格与描述时菜单关闭', async () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '/exp' } })
    await waitFor(() => expect(getMenuItems()).toHaveLength(1))
    fireEvent.change(ta, { target: { value: '/exp 只看数据库迁移部分' } })
    expect(document.querySelector('.skill-menu')).toBeFalsy()
  })

  it('无匹配时显示空提示，Enter 走正常发送语义', async () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '/zzz' } })
    await waitFor(() => expect(document.querySelector('.skill-menu .at-menu-empty')).toBeTruthy())
    expect(getMenuItems()).toHaveLength(0)
    fireEvent.keyDown(ta, { key: 'Enter' })
    expect(document.querySelector('.skill-menu')).toBeFalsy()
    expect(ta.value).toBe('')
  })

  it('斜杠不在首字符时不弹技能菜单', async () => {
    render(<App />)
    const ta = getTextarea()
    fireEvent.change(ta, { target: { value: '你好 /e' } })
    expect(document.querySelector('.skill-menu')).toBeFalsy()
    expect(apiFetchMock).not.toHaveBeenCalledWith('/api/skills')
  })
})
