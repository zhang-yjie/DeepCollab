// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { findBoldAnchor, measureFold } from '../lib/messageFold'
import { MessageItem } from '../components/MessageItem'
import type { ChatMessage } from '../store/messages'

function rect(top: number, height: number): DOMRect {
  return { x: 0, y: top, top, left: 0, right: 0, bottom: top + height, width: 0, height, toJSON: () => ({}) }
}

function build(html: string): HTMLElement {
  const el = document.createElement('div')
  el.innerHTML = html
  return el
}

afterEach(() => cleanup())

describe('findBoldAnchor 块级粗体锚点', () => {
  it('整段加粗的 p 作为第一个锚点', () => {
    const root = build('<p>过程</p><p><strong>结论</strong></p><p>正文</p>')
    expect(findBoldAnchor(root)?.textContent).toBe('结论')
  })

  it('标题视为块级粗体', () => {
    const root = build('<p>过程</p><h3>汇总</h3>')
    expect(findBoldAnchor(root)?.textContent).toBe('汇总')
  })

  it('行内加粗的段落不算锚点', () => {
    const root = build('<p>这里有 <strong>重点</strong> 词</p><p><strong>结论</strong></p>')
    expect(findBoldAnchor(root)?.textContent).toBe('结论')
  })

  it('段首加粗的段落作为锚点', () => {
    const root = build(
      '<p>过程</p><p><strong>原因</strong>：说明文字</p><p><strong>结论</strong></p>',
    )
    expect(findBoldAnchor(root)?.textContent).toBe('原因：说明文字')
  })

  it('没有块级粗体 → null', () => {
    const root = build('<p>纯段落</p><p>还有一段</p>')
    expect(findBoldAnchor(root)).toBeNull()
  })
})

describe('measureFold 折叠阈值', () => {
  it('锚点上方有足够高度且总高够 → 返回 offset/height', () => {
    const inner = build('<p>过程</p><p><strong>结论</strong></p>')
    inner.getBoundingClientRect = () => rect(0, 700)
    const anchor = inner.querySelector('strong')?.parentElement as HTMLElement
    anchor.getBoundingClientRect = () => rect(300, 20)
    expect(measureFold(inner)).toEqual({ offset: 300, height: 700 })
  })

  it('锚点上方过矮 → null', () => {
    const inner = build('<p><strong>结论</strong></p>')
    inner.getBoundingClientRect = () => rect(0, 700)
    const anchor = inner.querySelector('strong')?.parentElement as HTMLElement
    anchor.getBoundingClientRect = () => rect(100, 20)
    expect(measureFold(inner)).toBeNull()
  })

  it('总高过小 → null', () => {
    const inner = build('<p>过程</p><p><strong>结论</strong></p>')
    inner.getBoundingClientRect = () => rect(0, 300)
    const anchor = inner.querySelector('strong')?.parentElement as HTMLElement
    anchor.getBoundingClientRect = () => rect(200, 20)
    expect(measureFold(inner)).toBeNull()
  })
})

describe('MessageItem 完成后按首个块级粗体折叠', () => {
  const baseProps = {
    copiedId: null as string | null,
    onCopy: () => {},
    onOpenDrawer: () => {},
  }
  const mk = (over: Partial<ChatMessage>): ChatMessage =>
    ({ id: 'm1', convId: 'c1', role: 'main', content: '', ts: 1, ...over })

  it('流式期间不折叠；完成后折叠，点按钮展开/收起', () => {
    const content = '先读代码确认一下。\n\n**结论**\n\n最终交付如下。'
    const { container, rerender } = render(<MessageItem m={mk({ content, streaming: true })} {...baseProps} />)
    expect(screen.queryByText('详细工作内容')).toBeNull()

    const inner = container.querySelector('.msg-fold-inner') as HTMLElement
    inner.getBoundingClientRect = () => rect(0, 700)
    const anchor = inner.querySelector('strong')?.parentElement as HTMLElement
    anchor.getBoundingClientRect = () => rect(320, 20)

    rerender(<MessageItem m={mk({ content, streaming: false })} {...baseProps} />)

    expect(screen.getByText('详细工作内容')).toBeTruthy()
    const bar = container.querySelector('.msg-fold-bar') as HTMLElement
    expect(bar.getAttribute('aria-expanded')).toBe('false')
    expect(bar.querySelectorAll('svg path').length).toBe(1)
    const root = container.querySelector('.msg-fold-root') as HTMLElement
    expect(root.className).toContain('is-collapsed')
    expect(root.className).toContain('is-foldable')
    expect(root.style.height).toBe('380px')
    expect(inner.style.transform).toBe('translateY(-320px)')

    fireEvent.click(screen.getByText('详细工作内容'))
    expect(screen.getByText('详细工作内容')).toBeTruthy()
    expect(bar.getAttribute('aria-expanded')).toBe('true')
    expect(bar.querySelectorAll('svg path').length).toBe(2)
    expect(root.className).not.toContain('is-collapsed')
    expect(root.style.height).toBe('700px')
    expect(inner.style.transform).toBe('translateY(0px)')
  })

  it('没有锚点时回退旧的字符折叠（展开全文）', () => {
    render(<MessageItem m={mk({ content: '甲'.repeat(6000) })} {...baseProps} />)
    expect(screen.getByText('展开全文')).toBeTruthy()
  })
})
