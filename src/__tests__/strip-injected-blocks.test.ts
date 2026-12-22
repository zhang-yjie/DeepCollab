import { describe, expect, it } from 'vitest'
import { INJECTED_BLOCK_SPECS, stripInjectedBlocks } from '../lib/stripInjectedBlocks'

describe('stripInjectedBlocks', () => {
  it('剥离完整 sys_msg 块并保留正文', () => {
    expect(stripInjectedBlocks('<sys_msg><time>2026-10-29 10:17</time></sys_msg>\n现在是十点。')).toBe('现在是十点。')
  })

  it('剥离正文中夹带的注入块', () => {
    expect(stripInjectedBlocks('上文\n<sys_msg><time>2026-10-29 10:17</time></sys_msg>\n结论')).toBe('上文\n结论')
  })

  it('剥离流式未闭合的 sys_msg 残片', () => {
    expect(stripInjectedBlocks('当前时间大概是 <sys_msg><time>2026-10-29')).toBe('当前时间大概是 ')
  })

  it('剥离协作角色与历史消息行前缀标记', () => {
    expect(stripInjectedBlocks('【协作角色「砖家」发言（非你所说）】\n结论A')).toBe('结论A')
    expect(stripInjectedBlocks('【历史消息：用户当时对「砖家」说（非你所说，仅供背景参考）】\n结论B')).toBe('结论B')
  })

  it('连续多个注入块全部剥离', () => {
    expect(stripInjectedBlocks('<sys_msg><time>a</time></sys_msg><sys_msg><time>b</time></sys_msg>正文')).toBe('正文')
  })

  it('保留代码块与行内代码中的标签示例', () => {
    const text = '示例：\n```\n<sys_msg><time>x</time></sys_msg>\n```\n正文'
    expect(stripInjectedBlocks(text)).toBe(text)
    expect(stripInjectedBlocks('格式是 `<sys_msg>`')).toBe('格式是 `<sys_msg>`')
  })

  it('无标签正文原样返回', () => {
    expect(stripInjectedBlocks('普通正文，无注入标签')).toBe('普通正文，无注入标签')
    expect(stripInjectedBlocks('示例 <template> 不受影响')).toBe('示例 <template> 不受影响')
    expect(stripInjectedBlocks('')).toBe('')
  })

  it('白名单覆盖三类注入标记', () => {
    const keys = INJECTED_BLOCK_SPECS.map((s) => s.key)
    expect(keys).toContain('time')
    expect(keys).toContain('collab-speaker')
    expect(keys).toContain('history-addressee')
  })
})
