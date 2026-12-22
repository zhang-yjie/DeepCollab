                                          
                                                                  
import { describe, expect, it } from 'vitest'
import { groupMessages } from '../lib/groupMessages'
import type { ChatMessage } from '../store/messages'

function msg(id: string, role: ChatMessage['role']): ChatMessage {
  return { id, convId: 'c', role, content: '', ts: 0 }
}

describe('groupMessages（回合分组纯函数）', () => {
  it('空数组 → 空组', () => {
    expect(groupMessages([])).toEqual([])
  })

  it('纯 agent 消息（无 user，恢复会话场景）→ 单组', () => {
    const groups = groupMessages([msg('1', 'main'), msg('2', 'expert')])
    expect(groups).toHaveLength(1)
    expect(groups[0].messages.map((m) => m.id)).toEqual(['1', '2'])
    expect(groups[0].turnIndex).toBe(1)
  })

  it('user 开头 → 第一组以 user 起', () => {
    const groups = groupMessages([msg('1', 'user'), msg('2', 'main')])
    expect(groups).toHaveLength(1)
    expect(groups[0].messages.map((m) => m.id)).toEqual(['1', '2'])
  })

  it('以 user 为边界切分多轮（一问一答成组）', () => {
    const groups = groupMessages([
      msg('1', 'user'), msg('2', 'main'),
      msg('3', 'user'), msg('4', 'expert'), msg('5', 'main'),
    ])
    expect(groups).toHaveLength(2)
    expect(groups[0].messages.map((m) => m.id)).toEqual(['1', '2'])
    expect(groups[1].messages.map((m) => m.id)).toEqual(['3', '4', '5'])
  })

  it('连续 user 消息各自独立成组（前组仅含那条 user）', () => {
    const groups = groupMessages([
      msg('1', 'user'), msg('2', 'main'),
      msg('3', 'user'),
      msg('4', 'user'), msg('5', 'main'),
    ])
    expect(groups).toHaveLength(3)
    expect(groups[0].messages.map((m) => m.id)).toEqual(['1', '2'])
    expect(groups[1].messages.map((m) => m.id)).toEqual(['3'])
    expect(groups[2].messages.map((m) => m.id)).toEqual(['4', '5'])
  })

  it('turnIndex 从 1 连续递增（可见范围内回合序号）', () => {
    const groups = groupMessages([msg('1', 'user'), msg('2', 'main'), msg('3', 'user')])
    expect(groups.map((g) => g.turnIndex)).toEqual([1, 2])
  })

  it('不改变消息顺序、不合并/丢弃任何消息', () => {
    const input = [msg('1', 'user'), msg('2', 'expert'), msg('3', 'system'), msg('4', 'user')]
    const flat = groupMessages(input).flatMap((g) => g.messages.map((m) => m.id))
    expect(flat).toEqual(['1', '2', '3', '4'])
  })
})
