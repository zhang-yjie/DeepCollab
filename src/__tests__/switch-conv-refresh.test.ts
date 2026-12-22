// @vitest-environment node
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const APP = join(process.cwd(), 'src', 'App.tsx')

// 抽取 switchConv 函数体（从函数声明行到紧随其后的顶层缩进右花括号）
function extractSwitchConv(src: string): string {
  const lines = src.split('\n')
  const start = lines.findIndex((l) => l.includes('const switchConv = (convId: string)'))
  if (start < 0) return ''
  const out: string[] = []
  for (let i = start; i < lines.length; i++) {
    out.push(lines[i])
    if (i > start && lines[i] === '  }') break
  }
  return out.join('\n')
}

describe('App.tsx 切换会话时的会话列表刷新（c8）', () => {
  const src = readFileSync(APP, 'utf-8').replace(/\r\n/g, '\n')

  it('切换会话且目标会话不在 conversations 列表内时触发会话列表刷新请求', () => {
    expect(src).toContain('if (convId && !targetConv) void fetchConversations()')
    const body = extractSwitchConv(src)
    expect(body).toContain('const targetConv = sessionStore.get().conversations.find((c) => c.id === convId)')
    expect(body).toContain('if (convId && !targetConv) void fetchConversations()')
  })

  it('已在列表中的会话不产生额外的会话列表请求（刷新分支被 !targetConv 门控，且切换流程内仅此一处请求）', () => {
    const body = extractSwitchConv(src)
    expect(body.length).toBeGreaterThan(0)
    const calls = body.split('fetchConversations()').length - 1
    expect(calls).toBe(1)
    const callLine = body.split('\n').find((l) => l.includes('fetchConversations()'))!
    expect(callLine).toContain('if (convId && !targetConv)')
    // 门控要求 targetConv 为空才请求；命中列表时 targetConv 非空 → 不请求
    expect(callLine).not.toContain('if (convId)')
  })
})
