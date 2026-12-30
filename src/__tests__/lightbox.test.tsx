// @vitest-environment jsdom
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { API_BASE } from '../api'
import App from '../App'
import { Lightbox } from '../components/Lightbox'
import { MessageItem } from '../components/MessageItem'
import { lightboxStore, openLightbox } from '../store/lightbox'
import { messagesStore, type ChatMessage } from '../store/messages'
import { sessionStore } from '../store/session'

vi.mock('../api', () => ({
  API_BASE: 'http://127.0.0.1:8765',
  apiFetch: vi.fn(async () => ({
    ok: true,
    json: async () => ({ conv_id: 'conv-lb', messages: [], has_more: false, mode: '', gate: '', cost_total: 0, turns: [] }),
  })),
}))
vi.mock('../hooks/ws-manager', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  send: vi.fn(),
  getWsStatus: () => 'open',
  subscribeStatus: () => () => undefined,
  subscribeEvent: () => () => undefined,
}))

function mk(over: Partial<ChatMessage>): ChatMessage {
  return { id: 'm1', convId: 'c1', role: 'user', content: '带图消息', ts: Date.now(), ...over }
}

const baseProps = {
  copiedId: null as string | null,
  onCopy: () => {},
  onOpenDrawer: () => {},
}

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
    sessionStore.set({ activeConvId: 'conv-lb' })
  })
})

afterEach(() => {
  cleanup()
  act(() => {
    lightboxStore.set({ src: null })
  })
})

describe('Lightbox 灯箱', () => {
  it('打开后展示图片；点击图片不关闭；关闭按钮与遮罩点击关闭', () => {
    render(<Lightbox />)
    expect(screen.queryByRole('dialog')).toBeNull()
    act(() => openLightbox('data:image/png;base64,AAA'))
    const dialog = screen.getByRole('dialog', { name: '图片预览' })
    const img = dialog.querySelector('.lightbox-img') as HTMLImageElement
    expect(img.getAttribute('src')).toBe('data:image/png;base64,AAA')
    fireEvent.click(img)
    expect(lightboxStore.get().src).toBe('data:image/png;base64,AAA')
    fireEvent.click(screen.getByLabelText('关闭图片预览'))
    expect(lightboxStore.get().src).toBeNull()
    act(() => openLightbox('data:image/png;base64,BBB'))
    fireEvent.click(screen.getByRole('dialog', { name: '图片预览' }))
    expect(lightboxStore.get().src).toBeNull()
  })

  it('ESC 键关闭', () => {
    render(<Lightbox />)
    act(() => openLightbox('data:image/png;base64,AAA'))
    expect(lightboxStore.get().src).toBe('data:image/png;base64,AAA')
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(lightboxStore.get().src).toBeNull()
  })
})

describe('MessageItem 消息区图片单击放大', () => {
  it('data URL 图片点击 → 灯箱打开且地址一致', () => {
    render(
      <>
        <MessageItem m={mk({ images: ['data:image/png;base64,AAA'] })} {...baseProps} />
        <Lightbox />
      </>,
    )
    const img = document.querySelector('.msg-img') as HTMLImageElement
    expect(img.getAttribute('src')).toBe('data:image/png;base64,AAA')
    fireEvent.click(img)
    expect(lightboxStore.get().src).toBe('data:image/png;base64,AAA')
    expect(screen.getByRole('dialog', { name: '图片预览' })).toBeTruthy()
  })

  it('uploads 相对路径 → 灯箱地址解析为 API_BASE + /api 前缀', () => {
    render(<MessageItem m={mk({ images: ['uploads/c1/a.png'] })} {...baseProps} />)
    const img = document.querySelector('.msg-img') as HTMLImageElement
    expect(img.getAttribute('src')).toBe(`${API_BASE}/api/uploads/c1/a.png`)
    fireEvent.click(img)
    expect(lightboxStore.get().src).toBe(`${API_BASE}/api/uploads/c1/a.png`)
  })
})

describe('输入框待发送图片单击放大（App 集成）', () => {
  it('拖入图片 → 缩略图点击打开灯箱；移除按钮不受影响', async () => {
    render(<App />)
    const footer = await waitFor(() => {
      const el = document.querySelector('.input-area') as HTMLElement | null
      expect(el).toBeTruthy()
      return el as HTMLElement
    })
    fireEvent.drop(footer, {
      dataTransfer: { files: [new File(['abc'], 'a.png', { type: 'image/png' })] },
    } as unknown as EventInit)
    await waitFor(() => {
      expect(document.querySelector('.ia-thumb')).not.toBeNull()
    })
    fireEvent.click(document.querySelector('.ia-thumb') as HTMLElement)
    expect(document.querySelector('.lightbox-backdrop')).not.toBeNull()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(document.querySelector('.lightbox-backdrop')).toBeNull()
    fireEvent.click(document.querySelector('.ia-thumb-rm') as HTMLElement)
    expect(document.querySelector('.ia-thumb')).toBeNull()
  })

  it('撤回带图消息回填相对路径 → 缩略图与灯箱地址补 API_BASE 前缀', async () => {
    messagesStore.set({
      byConv: {
        'conv-lb': [
          { id: 'u-1', convId: 'conv-lb', role: 'user', content: '带图提问', ts: Date.now(), images: ['uploads/c1/a.png'], sendFailed: true },
        ],
      },
    })
    render(<App />)
    const retract = await waitFor(() => {
      const btn = screen.getByLabelText('撤回这条消息')
      expect(btn).toBeTruthy()
      return btn
    })
    fireEvent.click(retract)
    await waitFor(() => {
      expect(document.querySelector('.ia-thumb')).not.toBeNull()
    })
    const thumb = document.querySelector('.ia-thumb') as HTMLImageElement
    expect(thumb.getAttribute('src')).toBe(`${API_BASE}/api/uploads/c1/a.png`)
    fireEvent.click(thumb)
    expect(lightboxStore.get().src).toBe(`${API_BASE}/api/uploads/c1/a.png`)
  })
})
