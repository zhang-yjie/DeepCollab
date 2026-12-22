import { describe, expect, it } from 'vitest'
import { findToolLeakStart, sanitizeToolLeak } from '../lib/sanitizeToolLeak'

describe('findToolLeakStart', () => {
  it('识别 <tool_calls> 包裹形态', () => {
    expect(findToolLeakStart('<tool_calls>')).toBe(0)
    expect(findToolLeakStart('正文内容\n<tool_calls>\n<invoke name="x">')).toBe(5)
  })

  it('识别 DSML 变体', () => {
    expect(findToolLeakStart('<~DSML~tool_calls>')).toBe(0)
    expect(findToolLeakStart('前文 <~DSML~invoke name="cmd">')).toBe(3)
  })

  it('识别裸 invoke/parameter', () => {
    expect(findToolLeakStart('<invoke name="bash">')).toBe(0)
    expect(findToolLeakStart('<parameter name="cmd" string="true">')).toBe(0)
  })

  it('识别前缀缺失模糊形态（污染后）', () => {
    expect(findToolLeakStart('<nvoke name="bash">')).toBe(0)
    expect(findToolLeakStart('<arameter name="cmd" string="false">')).toBe(0)
  })

  it('识别全角尖括号 / 全角竖线污染变体', () => {
    expect(findToolLeakStart('＜tool_calls＞')).toBe(0)
    expect(findToolLeakStart('<tool｜calls>')).toBe(0)
    expect(findToolLeakStart('<｜｜DSML｜｜tool_calls>')).toBe(0)
  })

  it('识别 Qwen 风格 <tool_call>/<function=> 方言', () => {
    expect(findToolLeakStart('<tool_call>')).toBe(0)
    expect(findToolLeakStart('正文\n<tool_call>\n<function=command>')).toBe(3)
    expect(findToolLeakStart('<<parameter=command>cd /d E:\\soft\\m</parameter>')).toBe(0)
    expect(findToolLeakStart('前情 <parameter=timeout>300</parameter>')).toBe(3)
  })

  it('无泄漏返回 -1', () => {
    expect(findToolLeakStart('正常正文，无工具标签')).toBe(-1)
    expect(findToolLeakStart('示例 <template> 不是工具调用')).toBe(-1)
    expect(findToolLeakStart('请实现 <function> 回调')).toBe(-1)
    expect(findToolLeakStart('')).toBe(-1)
  })
})

describe('sanitizeToolLeak', () => {
  it('保留泄漏标签前的正文', () => {
    expect(sanitizeToolLeak('结论：已完成。\n<tool_calls>\n<invoke name="x">')).toBe('结论：已完成。')
  })

  it('整体都是泄漏 XML 时返回空串', () => {
    expect(sanitizeToolLeak('<tool_calls><invoke name="x">')).toBe('')
  })

  it('Qwen 风格泄漏保留标签前正文', () => {
    expect(sanitizeToolLeak('结论：此问题已定位。\n<tool_call>\n<function=command>')).toBe('结论：此问题已定位。')
    expect(sanitizeToolLeak('<tool_call><function=command>\n<parameter=timeout>300')).toBe('')
  })

  it('未命中原样返回', () => {
    expect(sanitizeToolLeak('普通内容')).toBe('普通内容')
    expect(sanitizeToolLeak('示例 <function> 不拦截')).toBe('示例 <function> 不拦截')
  })
})
