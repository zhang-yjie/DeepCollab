// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest'
import { act, cleanup, render } from '@testing-library/react'
import { RoleBadge } from '../components/RoleBadge'
import { sessionStore } from '../store/session'

const dotText = () => document.querySelector('.role-badge')?.textContent

describe('消息头角色徽标跟随设置里的图标字', () => {
  afterEach(() => {
    cleanup()
    act(() => sessionStore.set({ roleDots: {} }))
  })

  it('未配置图标字时显示默认字', () => {
    act(() => sessionStore.set({ roleDots: {} }))
    render(<RoleBadge role="main" />)
    expect(dotText()).toBe('大')
  })

  it('配置图标字后显示配置字', () => {
    act(() => sessionStore.set({ roleDots: { main: '天' } }))
    render(<RoleBadge role="main" />)
    expect(dotText()).toBe('天')
  })

  it('图标字为空串时回退默认字', () => {
    act(() => sessionStore.set({ roleDots: { main: '' } }))
    render(<RoleBadge role="main" />)
    expect(dotText()).toBe('大')
  })

  it('临时工角色显示默认字临', () => {
    act(() => sessionStore.set({ roleDots: {} }))
    render(<RoleBadge role="subtask" />)
    expect(dotText()).toBe('临')
  })
})
