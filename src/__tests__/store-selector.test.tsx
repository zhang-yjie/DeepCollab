// @vitest-environment jsdom
                                                                 
                                                                              
                                                                               
                                           
                                                     
                                                           
import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, renderHook, act } from '@testing-library/react'

import { createStore, useStore } from '../store/createStore'
import { pipelineStore, usePipelineMode } from '../store/pipeline'
import { messagesStore, useMessages, switchConversation } from '../store/messages'

afterEach(() => {
  cleanup()
})

                                                            
                                                 
const stableObjectSelector = (s: { a: number; b: string }) => ({ a: s.a, b: s.b })

describe('useStore 对象 selector 引用稳定（防白屏）', () => {
  it('模块级对象 selector：连续无变更渲染不崩溃、值正确', () => {
    const store = createStore<{ a: number; b: string }>({ a: 1, b: 'x' })
    const { result, rerender } = renderHook(() => useStore(store, stableObjectSelector))
                                                       
    for (let i = 0; i < 10; i++) rerender()
    expect(result.current).toEqual({ a: 1, b: 'x' })
  })

  it('数据更新后返回新引用且值正确', () => {
    const store = createStore<{ a: number }>({ a: 1 })
    const { result } = renderHook(() => useStore(store, (s) => ({ a: s.a })))
    act(() => store.set({ a: 2 }))
    expect(result.current).toEqual({ a: 2 })
  })

  it('pipeline 原始值 selector（usePipelineMode）正常', () => {
    const { result } = renderHook(() => usePipelineMode())
    expect(result.current).toBeNull()
    act(() => pipelineStore.set({ mode: 'solo' }))
    expect(result.current).toBe('solo')
  })
})

describe('useMessages 空会话稳定引用（v3.23 黑屏回归）', () => {
  it('新建会话（byConv 无该 convId）：连续渲染引用稳定，不崩溃', () => {
    const convId = 'conv-new-empty'
    const { result, rerender } = renderHook(() => useMessages(convId))
    expect(result.current).toEqual([])
    const ref1 = result.current
    for (let i = 0; i < 10; i++) rerender()
    expect(result.current).toBe(ref1)                  
    expect(result.current).toEqual([])
  })

  it('切换会话 + 有消息后返回真实消息数组', () => {
    const convId = 'conv-has-msgs'
    act(() => {
      switchConversation(convId)
      messagesStore.set({ byConv: { ...messagesStore.get().byConv, [convId]: [{ id: 'm1', role: 'user', content: 'hi', ts: 1, convId }] } })
    })
    const { result } = renderHook(() => useMessages(convId))
    expect(result.current).toHaveLength(1)
    expect(result.current[0].content).toBe('hi')
  })
})
