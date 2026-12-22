                                          
                                                    
import { describe, expect, it, beforeEach } from 'vitest'
import { isConversationRunning, sessionStore, setRunningConvId } from '../store/session'

describe('setRunningConvId（per-conversation 运行标记）', () => {
  beforeEach(() => {
                                        
    for (const id of sessionStore.get().runningConvIds) setRunningConvId(id, false)
    sessionStore.set({ runningConvIds: [] })
  })

  it('标记会话 → 列表加入 + isConversationRunning 为 true', () => {
    setRunningConvId('c1', true)
    expect(sessionStore.get().runningConvIds).toEqual(['c1'])
    expect(isConversationRunning('c1')).toBe(true)
    expect(isConversationRunning('c2')).toBe(false)
  })

  it('多会话并行：两会话同时标记，互不影响', () => {
    setRunningConvId('c1', true)
    setRunningConvId('c2', true)
    expect(sessionStore.get().runningConvIds).toContain('c1')
    expect(sessionStore.get().runningConvIds).toContain('c2')
    expect(isConversationRunning('c1')).toBe(true)
    expect(isConversationRunning('c2')).toBe(true)
  })

  it('重复标记同一会话 → 列表不重复（数组引用不变）', () => {
    setRunningConvId('c1', true)
    const first = sessionStore.get().runningConvIds
    setRunningConvId('c1', true)
    expect(sessionStore.get().runningConvIds).toEqual(['c1'])
    expect(sessionStore.get().runningConvIds).toBe(first)
  })

  it('移除标记 → 列表删除 + isConversationRunning 为 false；未标记会话移除不触发变更', () => {
    setRunningConvId('c1', true)
    setRunningConvId('c1', false)
    expect(sessionStore.get().runningConvIds).toEqual([])
    expect(isConversationRunning('c1')).toBe(false)
    const first = sessionStore.get().runningConvIds
    setRunningConvId('c2', false)
    expect(sessionStore.get().runningConvIds).toBe(first)
  })

  it('空 id 忽略（不增删不触发变更）', () => {
    setRunningConvId('', true)
    setRunningConvId('', false)
    expect(sessionStore.get().runningConvIds).toEqual([])
  })
})
