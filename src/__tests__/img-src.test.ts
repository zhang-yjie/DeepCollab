import { describe, expect, it } from 'vitest'
import { API_BASE } from '../api'
import { resolveImageSrc } from '../lib/imgSrc'

describe('resolveImageSrc（消息图片地址解析）', () => {
  it('uploads 相对路径 → 补 /api 前缀', () => {
    expect(resolveImageSrc('uploads/c1/a.png')).toBe(`${API_BASE}/api/uploads/c1/a.png`)
  })

  it('前导斜杠的相对路径 → 归一化为单斜杠', () => {
    expect(resolveImageSrc('/uploads/c1/a.png')).toBe(`${API_BASE}/api/uploads/c1/a.png`)
  })

  it('已带 api/ 前缀的路径 → 不重复拼接 api', () => {
    expect(resolveImageSrc('api/uploads/c1/a.png')).toBe(`${API_BASE}/api/uploads/c1/a.png`)
    expect(resolveImageSrc('/api/uploads/c1/a.png')).toBe(`${API_BASE}/api/uploads/c1/a.png`)
  })

  it('data URL → 原样返回', () => {
    expect(resolveImageSrc('data:image/png;base64,AAA')).toBe('data:image/png;base64,AAA')
  })

  it('http(s) 绝对地址 → 原样返回', () => {
    expect(resolveImageSrc('https://example.com/a.png')).toBe('https://example.com/a.png')
    expect(resolveImageSrc('http://example.com/a.png')).toBe('http://example.com/a.png')
  })

  it('空值 → 返回空串', () => {
    expect(resolveImageSrc('')).toBe('')
    expect(resolveImageSrc(null)).toBe('')
    expect(resolveImageSrc(undefined)).toBe('')
  })
})
