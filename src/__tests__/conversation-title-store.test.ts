                                          
                                  
import { describe, expect, it, beforeEach } from 'vitest'
import { conversationTitleToStore, sessionStore } from '../store/session'

function mkConv(id: string, title: string) {
  return { id, title, expertise: [], skill: '', mode: '', permissionMode: '', costTotal: 0, tokensTotal: 0, updatedAt: '', createdAt: '', projectId: '', starred: false }
}

describe('conversationTitleToStore（自动命名同步侧栏）', () => {
  beforeEach(() => {
    sessionStore.set({ conversations: [mkConv('c1', '新会话'), mkConv('c2', '既有会话')] })
  })

  it('事件更新对应会话 title，列表其余项与长度不变', () => {
    conversationTitleToStore({ type: 'conversation_title', conversation_id: 'c1', title: '帮我写个排序' })
    const convs = sessionStore.get().conversations
    expect(convs.find((c) => c.id === 'c1')?.title).toBe('帮我写个排序')
    expect(convs.find((c) => c.id === 'c2')?.title).toBe('既有会话')
    expect(convs.length).toBe(2)
  })

  it('未知 convId / 空 title / 非本事件类型 → 列表不变', () => {
    conversationTitleToStore({ type: 'conversation_title', conversation_id: 'nope', title: 'x' })
    conversationTitleToStore({ type: 'conversation_title', conversation_id: 'c1', title: '   ' })
    conversationTitleToStore({ type: 'scene_updated', conversation_id: 'c1', scene: 'x' } as never)
    const convs = sessionStore.get().conversations
    expect(convs.find((c) => c.id === 'c1')?.title).toBe('新会话')
    expect(convs.find((c) => c.id === 'c2')?.title).toBe('既有会话')
  })
})
