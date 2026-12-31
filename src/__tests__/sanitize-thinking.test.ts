import { describe, expect, it } from 'vitest'
import { stripThinkingBlocks } from '../lib/sanitizeThinking'

describe('stripThinkingBlocks', () => {
  it('剥离夹在正文中的 thinking 块并保留块外正文', () => {
    expect(stripThinkingBlocks('前文\n\n<thinking>内部推理</thinking>\n\n后文')).toBe('前文\n\n后文')
  })

  it('剥离连续多个 thinking 块', () => {
    expect(stripThinkingBlocks('A<thinking>1</thinking>B<thinking>2</thinking>C')).toBe('ABC')
  })

  it('未闭合 thinking 块截断到块前', () => {
    expect(stripThinkingBlocks('结论<thinking>未闭合')).toBe('结论')
    expect(stripThinkingBlocks('<thinking>整段')).toBe('')
  })

  it('孤立闭合标签被移除', () => {
    expect(stripThinkingBlocks('甲</thinking>乙')).toBe('甲乙')
  })

  it('无 thinking 标签原样返回，不误伤普通尖括号文本', () => {
    const s = '普通正文 a < b，示例 <template> 不受影响'
    expect(stripThinkingBlocks(s)).toBe(s)
    expect(stripThinkingBlocks('')).toBe('')
  })

  it('大小写变体同样剥离', () => {
    expect(stripThinkingBlocks('x<Thinking>y</Thinking>z')).toBe('xz')
  })
})
