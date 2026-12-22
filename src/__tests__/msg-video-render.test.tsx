// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { cleanup, render } from '@testing-library/react'
import { MessageItem } from '../components/MessageItem'
import type { ChatMessage } from '../store/messages'
import { subtasksStore } from '../store/subtasks'

function mk(over: Partial<ChatMessage>): ChatMessage {
  return { id: 'm1', convId: 'c1', role: 'main', content: '正文内容', ts: Date.now(), ...over }
}

const baseProps = {
  copiedId: null as string | null,
  onCopy: () => {},
  onSupplement: () => {},
  onOpenDrawer: () => {},
}

beforeEach(() => {
  subtasksStore.set({ byId: {}, order: [] })
})

afterEach(() => cleanup())

describe('消息内视频渲染', () => {
  it('videos 里的 mp4 渲染为带 controls 的 video 元素', () => {
    const { container } = render(<MessageItem m={mk({ videos: ['uploads/c1/v.mp4'] })} {...baseProps} />)
    const wrap = container.querySelector('.msg-videos') as HTMLElement
    expect(wrap).toBeTruthy()
    const v = wrap.querySelector('video.msg-video') as HTMLVideoElement
    expect(v).toBeTruthy()
    expect(v.getAttribute('src')).toContain('/api/uploads/c1/v.mp4')
    expect(v.hasAttribute('controls')).toBe(true)
    expect(v.getAttribute('playsinline')).not.toBeNull()
  })

  it('图片仍渲染为 img，不产生 video', () => {
    const { container } = render(<MessageItem m={mk({ images: ['uploads/c1/a.png'] })} {...baseProps} />)
    expect(container.querySelectorAll('img.msg-img').length).toBe(1)
    expect(container.querySelector('video')).toBeNull()
  })

  it('图片与视频并存时分别渲染', () => {
    const { container } = render(
      <MessageItem m={mk({ images: ['uploads/c1/a.png'], videos: ['uploads/c1/v.mp4', 'uploads/c1/w.mp4'] })} {...baseProps} />,
    )
    expect(container.querySelectorAll('img.msg-img').length).toBe(1)
    expect(container.querySelectorAll('video.msg-video').length).toBe(2)
  })

  it('无 videos 字段时不渲染视频容器', () => {
    const { container } = render(<MessageItem m={mk({})} {...baseProps} />)
    expect(container.querySelector('.msg-videos')).toBeNull()
  })
})
