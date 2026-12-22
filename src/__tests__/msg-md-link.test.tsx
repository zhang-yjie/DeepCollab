// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MarkdownBody, MsgContent } from '../components/MsgContent'

vi.mock('../api', () => ({ API_BASE: 'http://127.0.0.1:8765' }))

function setElectronApi(api: unknown) {
  ;(window as unknown as { electronAPI?: unknown }).electronAPI = api
}

afterEach(() => {
  cleanup()
  delete (window as unknown as { electronAPI?: unknown }).electronAPI
})

describe('正文 markdown 链接渲染', () => {
  it('外链渲染为 a 且带 target=_blank 与 rel', () => {
    render(<MsgContent text={'[官网](https://example.com/doc)'} />)
    const a = screen.getByRole('link', { name: '官网' }) as HTMLAnchorElement
    expect(a.getAttribute('href')).toBe('https://example.com/doc')
    expect(a.getAttribute('target')).toBe('_blank')
    expect(a.getAttribute('rel')).toBe('noreferrer noopener')
  })

  it('历史思考与正文共用同一链接组件', () => {
    render(<MarkdownBody text={'[文档](https://example.com/a)'} />)
    expect(screen.getByRole('link', { name: '文档' }).getAttribute('href')).toBe('https://example.com/a')
  })
})

describe('正文 markdown 链接点击', () => {
  it('Electron 环境下点击外链交给系统浏览器并阻止窗口内导航', () => {
    const openExternal = vi.fn(() => Promise.resolve('ok'))
    setElectronApi({ openExternal })
    render(<MsgContent text={'[官网](https://example.com/doc)'} />)
    const notPrevented = fireEvent.click(screen.getByRole('link', { name: '官网' }))
    expect(openExternal).toHaveBeenCalledWith('https://example.com/doc')
    expect(notPrevented).toBe(false)
  })

  it('mailto 链接同样交给系统处理', () => {
    const openExternal = vi.fn(() => Promise.resolve('ok'))
    setElectronApi({ openExternal })
    render(<MsgContent text={'[写信](mailto:a@b.com)'} />)
    fireEvent.click(screen.getByRole('link', { name: '写信' }))
    expect(openExternal).toHaveBeenCalledWith('mailto:a@b.com')
  })

  it('锚点链接不当作外链拦截', () => {
    const openExternal = vi.fn(() => Promise.resolve('ok'))
    setElectronApi({ openExternal })
    render(<MsgContent text={'[跳转](#section)'} />)
    fireEvent.click(screen.getByRole('link', { name: '跳转' }))
    expect(openExternal).not.toHaveBeenCalled()
  })

  it('无 electronAPI 时点击不抛错（回退浏览器新窗口打开）', () => {
    render(<MsgContent text={'[官网](https://example.com/doc)'} />)
    expect(() => fireEvent.click(screen.getByRole('link', { name: '官网' }))).not.toThrow()
  })
})
