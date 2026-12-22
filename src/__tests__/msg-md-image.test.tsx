// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { API_BASE } from '../api'
import { HistoryThinking, MsgContent } from '../components/MsgContent'
import { Lightbox } from '../components/Lightbox'
import { lightboxStore } from '../store/lightbox'

vi.mock('../api', () => ({ API_BASE: 'http://127.0.0.1:8765' }))

afterEach(() => {
  cleanup()
  act(() => {
    lightboxStore.set({ src: null })
  })
})

function mdImg(): HTMLImageElement {
  return document.querySelector('.msg-md-img') as HTMLImageElement
}

describe('正文 markdown 图片地址解析', () => {
  it('相对 uploads 路径补全为 API_BASE + /api 前缀并保留 alt', () => {
    render(<MsgContent text={'![窗台上的小猫咪](uploads/c1/a.png)'} />)
    const img = mdImg()
    expect(img.getAttribute('src')).toBe(`${API_BASE}/api/uploads/c1/a.png`)
    expect(img.getAttribute('alt')).toBe('窗台上的小猫咪')
  })

  it('已带 /api 前缀的地址不重复拼接', () => {
    render(<MsgContent text={'![](/api/uploads/c1/a.png)'} />)
    expect(mdImg().getAttribute('src')).toBe(`${API_BASE}/api/uploads/c1/a.png`)
  })

  it('绝对 http 地址原样保留', () => {
    render(<MsgContent text={'![](https://example.com/a.png)'} />)
    expect(mdImg().getAttribute('src')).toBe('https://example.com/a.png')
  })

  it('空地址不渲染空壳 img（避免浏览器按当前页地址请求破图）', () => {
    render(<MsgContent text={'![]()'} />)
    expect(document.querySelector('.msg-md-img')).toBeNull()
  })

  it('点击正文图片打开灯箱且地址与补全结果一致', () => {
    render(
      <>
        <MsgContent text={'![](uploads/c1/a.png)'} />
        <Lightbox />
      </>,
    )
    fireEvent.click(mdImg())
    expect(lightboxStore.get().src).toBe(`${API_BASE}/api/uploads/c1/a.png`)
    expect(screen.getByRole('dialog', { name: '图片预览' })).toBeTruthy()
  })
})

describe('历史思考 markdown 图片地址解析', () => {
  it('展开后图片同样完成地址补全', () => {
    render(<HistoryThinking text={'![过程](uploads/c1/b.png)'} />)
    expect(document.querySelector('.msg-md-img')).toBeNull()
    fireEvent.click(screen.getByLabelText('查看历史思考过程'))
    expect(mdImg().getAttribute('src')).toBe(`${API_BASE}/api/uploads/c1/b.png`)
  })
})

describe('正文 markdown 视频地址解析', () => {
  it('mp4 路径渲染为带控件的 video 且地址完成补全', () => {
    render(<MsgContent text={'![生成的视频](uploads/c1/v.mp4)'} />)
    expect(document.querySelector('.msg-md-img')).toBeNull()
    const v = document.querySelector('video.msg-video') as HTMLVideoElement
    expect(v).toBeTruthy()
    expect(v.getAttribute('src')).toBe(`${API_BASE}/api/uploads/c1/v.mp4`)
    expect(v.hasAttribute('controls')).toBe(true)
  })

  it('带查询串的 mp4 地址同样识别为视频', () => {
    render(<MsgContent text={'![](uploads/c1/v.mp4?t=1)'} />)
    expect(document.querySelector('video.msg-video')).toBeTruthy()
  })
})
