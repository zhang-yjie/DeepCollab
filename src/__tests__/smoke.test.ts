                                            
                                                                 
                                           
import { describe, expect, it, beforeEach } from 'vitest'

import { createStore } from '../store/createStore'
import {
  messagesStore,
  streamingEventToStore,
  startStreamingMessage,
  endThinkingSeg,
  doneEventToStore,
  finalizeStreamingForConfirm,
  noticeEventToStore,
  switchConversation,
  restoreConversationMessages,
  appendMessage,
  toolEventToStore,
  type ChatMessage,
} from '../store/messages'

describe('createStore 极简域 store', () => {
  it('get/set/subscribe 基础语义', () => {
    const s = createStore<{ n: number }>({ n: 1 })
    expect(s.get().n).toBe(1)
    let calls = 0
    const unsub = s.subscribe(() => calls++)
    s.set({ n: 2 })
    expect(s.get().n).toBe(2)
    expect(calls).toBe(1)
    unsub()
    s.set({ n: 3 })
    expect(calls).toBe(1)           
  })

  it('set 支持函数式 updater', () => {
    const s = createStore<{ n: number }>({ n: 1 })
    s.set((prev) => ({ n: prev.n + 10 }))
    expect(s.get().n).toBe(11)
  })
})

describe('messages 事件分发（§15.6-2 + P2-1 会话隔离）', () => {
  const base: ChatMessage = {
    id: 'm1', convId: 'c1', role: 'main', content: '', streaming: true, ts: 1,
  }

  beforeEach(() => {
    messagesStore.set({ byConv: { c1: [base] } })
  })

  it('streaming token 增量追加到指定会话最后一条流式消息', () => {
    streamingEventToStore({ type: 'token', delta: '你', conversation_id: 'c1' })
    streamingEventToStore({ type: 'token', delta: '好', conversation_id: 'c1' })
    const last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.content).toBe('你好')
  })

  it('streaming reasoning 增量写入 thinking 折叠块', () => {
    streamingEventToStore({ type: 'reasoning', delta: '思考', conversation_id: 'c1' })
    const last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.thinking).toBe('思考')
  })

  it('done 事件定稿：streaming=false + 锚点完成度落位', () => {
    doneEventToStore({
      type: 'done', content: '完成汇报', conversation_id: 'c1',
      anchor_completion: { deliverable_reviewed: true },
    })
    const last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.streaming).toBe(false)
    expect(last.content).toBe('完成汇报')
    expect(last.anchorCompletion?.deliverable_reviewed).toBe(true)
  })

                                                     
                                                           
                                            
                                          

  it('C2 修复：reasoning_start 创建流式占位消息（思考期即时反馈，重复触发不重复建）', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: '你好', ts: 1 }] } })
    startStreamingMessage('c1')
    let msgs = messagesStore.get().byConv['c1']
    expect(msgs.length).toBe(2)
    expect(msgs[1].role).toBe('main')
    expect(msgs[1].streaming).toBe(true)
    expect(msgs[1].content).toBe('')
                                           
    startStreamingMessage('c1')
    msgs = messagesStore.get().byConv['c1']
    expect(msgs.length).toBe(2)
  })

  it('C2 修复：无流式消息时 token 增量自动创建占位并累积（打字机效果恢复）', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: 'hi', ts: 1 }] } })
    streamingEventToStore({ type: 'token', delta: '你', conversation_id: 'c1' })
    streamingEventToStore({ type: 'token', delta: '好', conversation_id: 'c1' })
    const last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.role).toBe('main')
    expect(last.streaming).toBe(true)
    expect(last.content).toBe('你好')
  })

  it('C2 修复：无流式消息时 reasoning 增量自动创建占位并写入 thinking 折叠块', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: 'hi', ts: 1 }] } })
    streamingEventToStore({ type: 'reasoning', delta: '思考中', conversation_id: 'c1' })
    const last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.role).toBe('main')
    expect(last.streaming).toBe(true)
    expect(last.content).toBe('')
    expect(last.thinking).toBe('思考中')
  })

  it('C2 全链路：reasoning_start → reasoning 增量 → token 增量 → done 定稿（thinking 保留）', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: '需求', ts: 1 }] } })
    startStreamingMessage('c1')
    streamingEventToStore({ type: 'reasoning', delta: '分析', conversation_id: 'c1' })
    streamingEventToStore({ type: 'reasoning', delta: '需求', conversation_id: 'c1' })
    streamingEventToStore({ type: 'token', delta: '方案', conversation_id: 'c1' })
    streamingEventToStore({ type: 'token', delta: '如下', conversation_id: 'c1' })
    let last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.thinking).toBe('分析需求')
    expect(last.content).toBe('方案如下')
    doneEventToStore({ type: 'done', content: '最终方案', conversation_id: 'c1' })
    last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.streaming).toBe(false)
    expect(last.content).toBe('最终方案')
    expect(last.thinking).toBe('分析需求')
  })

                                                       

  it('v3.46：reasoning_start 带 seg_id 开多段思考（同段增量追加、不重复开段）', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: 'hi', ts: 1 }] } })
    startStreamingMessage('c1', { seg_id: 'seg-1', role: 'main' })
    streamingEventToStore({ type: 'reasoning', seg_id: 'seg-1', delta: '第一段', conversation_id: 'c1' })
    streamingEventToStore({ type: 'reasoning', seg_id: 'seg-1', delta: '思考', conversation_id: 'c1' })
                                
    startStreamingMessage('c1', { seg_id: 'seg-2', role: 'worker' })
    streamingEventToStore({ type: 'reasoning', seg_id: 'seg-2', delta: '第二段', conversation_id: 'c1' })
    const last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    const thinkingSegs = (last.flow ?? []).filter((s) => s.kind === 'thinking')
    expect(thinkingSegs.length).toBe(2)          
    expect(thinkingSegs[0].segId).toBe('seg-1')
    expect(thinkingSegs[0].text).toBe('第一段思考')
    expect(thinkingSegs[0].role).toBe('main')
    expect(thinkingSegs[1].segId).toBe('seg-2')
    expect(thinkingSegs[1].text).toBe('第二段')
    expect(thinkingSegs[1].role).toBe('worker')
                                      
    startStreamingMessage('c1', { seg_id: 'seg-1', role: 'main' })
    const again = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect((again.flow ?? []).filter((s) => s.kind === 'thinking').length).toBe(2)
  })

  it('v3.46：因果链 flow——思考段 done 后 token 开正文段，交错顺序保持', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: 'hi', ts: 1 }] } })
    startStreamingMessage('c1', { seg_id: 'seg-1', role: 'main' })
    streamingEventToStore({ type: 'reasoning', seg_id: 'seg-1', delta: '思考一', conversation_id: 'c1' })
    endThinkingSeg('c1', 'seg-1')
    streamingEventToStore({ type: 'token', delta: '正文一', conversation_id: 'c1' })
                                            
    startStreamingMessage('c1', { seg_id: 'seg-2', role: 'expert' })
    streamingEventToStore({ type: 'reasoning', seg_id: 'seg-2', delta: '思考二', conversation_id: 'c1' })
    endThinkingSeg('c1', 'seg-2')
    streamingEventToStore({ type: 'token', delta: '正文二', conversation_id: 'c1' })
    const last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    const kinds = (last.flow ?? []).map((s) => s.kind)
    expect(kinds).toEqual(['thinking', 'text', 'thinking', 'text'])
    expect(last.flow?.[0].done).toBe(true)                       
    expect(last.flow?.[2].done).toBe(true)
    expect(last.content).toBe('正文一正文二') // content 全文照常累积
  })

  it('v3.46：endThinkingSeg 带 seg_id 只闭合对应段；不带 seg_id 闭合最后未闭合段', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: 'hi', ts: 1 }] } })
    startStreamingMessage('c1', { seg_id: 'seg-1', role: 'main' })
    streamingEventToStore({ type: 'reasoning', seg_id: 'seg-1', delta: 'A', conversation_id: 'c1' })
    startStreamingMessage('c1', { seg_id: 'seg-2', role: 'main' })
    streamingEventToStore({ type: 'reasoning', seg_id: 'seg-2', delta: 'B', conversation_id: 'c1' })
    endThinkingSeg('c1', 'seg-1')
    let last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.flow?.[0].done).toBe(true)
    expect(last.flow?.[1].done).toBeUndefined()             
    endThinkingSeg('c1') // 无 seg_id → 闭合最后未闭合段
    last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.flow?.[1].done).toBe(true)
  })

  it('v3.46：无 seg_id 的 reasoning（旧后端/旧事件）回落 thinking 字符串，行为不变', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: 'hi', ts: 1 }] } })
    streamingEventToStore({ type: 'reasoning', delta: '旧', conversation_id: 'c1' })
    streamingEventToStore({ type: 'reasoning', delta: '协议', conversation_id: 'c1' })
    const last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.thinking).toBe('旧协议')
    expect(last.flow).toBeUndefined()
  })

  it('v3.46：done 定稿后 flow 保留（多段思考历史可查，不随定稿丢失）', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: 'hi', ts: 1 }] } })
    startStreamingMessage('c1', { seg_id: 'seg-1', role: 'main' })
    streamingEventToStore({ type: 'reasoning', seg_id: 'seg-1', delta: '思考', conversation_id: 'c1' })
    endThinkingSeg('c1', 'seg-1')
    streamingEventToStore({ type: 'token', delta: '正文', conversation_id: 'c1' })
    doneEventToStore({ type: 'done', content: '最终正文', conversation_id: 'c1' })
    const last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.streaming).toBe(false)
    expect(last.content).toBe('最终正文')
    expect(last.flow).toHaveLength(2)                       
    expect(last.flow?.[0]).toMatchObject({ kind: 'thinking', segId: 'seg-1', done: true })
    expect(last.flow?.[1]).toMatchObject({ kind: 'text' })
  })

  it('v3.46.1：error 定稿流式消息（清「思考中…」残留；无流式消息时 no-op 安全）', () => {    // 流式进行中（思考段未闭合）→ error 到达 → 定稿（streaming=false，flow 保留）
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: 'hi', ts: 1 }] } })
    startStreamingMessage('c1', { seg_id: 'seg-1', role: 'main' })
    streamingEventToStore({ type: 'reasoning', seg_id: 'seg-1', delta: '思考中', conversation_id: 'c1' })
    let last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.streaming).toBe(true)
    finalizeStreamingForConfirm('c1')
    last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.streaming).toBe(false)                     
    expect(last.flow?.[0]).toMatchObject({ kind: 'thinking', segId: 'seg-1' }) // 内容保留
                                         
    messagesStore.set({ byConv: { c1: [{ id: 'u2', convId: 'c1', role: 'user', content: '提问', ts: 9 }] } })
    expect(() => finalizeStreamingForConfirm('c1')).not.toThrow()
    expect(messagesStore.get().byConv['c1'].length).toBe(1)
  })

  it('C2 修复：流式中途插入 system 提示（busy）不拆条，done 原位定稿', () => {    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: 'hi', ts: 1 }] } })
    startStreamingMessage('c1')
    streamingEventToStore({ type: 'reasoning', delta: '思考', conversation_id: 'c1' })
                                                        
    noticeEventToStore({ type: 'busy', message: '信息引导中...', conversation_id: 'c1' })
    const sys = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(sys.role).toBe('system')
                                   
    streamingEventToStore({ type: 'token', delta: '答', conversation_id: 'c1' })
    streamingEventToStore({ type: 'token', delta: '案', conversation_id: 'c1' })
    const msgs = messagesStore.get().byConv['c1']
    const mainMsgs = msgs.filter((m) => m.role === 'main')
    expect(mainMsgs.length).toBe(1)       
    expect(mainMsgs[0].content).toBe('答案')
    expect(mainMsgs[0].thinking).toBe('思考')
    expect(msgs[msgs.length - 1].role).toBe('system') // system 提示保持在末尾
                                               
    doneEventToStore({ type: 'done', content: '最终答案', conversation_id: 'c1' })
    const after = messagesStore.get().byConv['c1']
    const mainAfter = after.filter((m) => m.role === 'main')
    expect(mainAfter.length).toBe(1)
    expect(mainAfter[0].streaming).toBe(false)
    expect(mainAfter[0].content).toBe('最终答案')
    expect(after[after.length - 1].role).toBe('system')
  })

  it('v3.46.2：tool_event 无流式消息时自动创建占位挂载（模型不思考直接调工具）', () => {
    messagesStore.set({ byConv: { c1: [{ id: 'u1', convId: 'c1', role: 'user', content: '查天气', ts: 1 }] } })
                                                             
    toolEventToStore({
      type: 'tool_event', name: 'web_fetch', status: 'running',
      tool_call_id: 'call-1', conversation_id: 'c1',
      arguments: { url: 'https://weather.com' },
    })
    let msgs = messagesStore.get().byConv['c1']
    expect(msgs.length).toBe(2)          
    expect(msgs[1].role).toBe('main')
    expect(msgs[1].streaming).toBe(true)
    expect(msgs[1].tools).toHaveLength(1)
    expect(msgs[1].tools?.[0]).toMatchObject({ id: 'call-1', name: 'web_fetch', status: 'running' })
                      
    toolEventToStore({
      type: 'tool_event', name: 'web_fetch', status: 'done',
      tool_call_id: 'call-1', conversation_id: 'c1',
      result: { success: true, message: '抓取成功' },
    })
    msgs = messagesStore.get().byConv['c1']
    expect(msgs[1].tools?.[0].status).toBe('done')
    expect(msgs[1].tools?.[0].result?.success).toBe(true)
                        
    doneEventToStore({ type: 'done', content: '明天晴', conversation_id: 'c1' })
    const last = messagesStore.get().byConv['c1'][messagesStore.get().byConv['c1'].length - 1]
    expect(last.streaming).toBe(false)
    expect(last.tools).toHaveLength(1)
    expect(last.content).toBe('明天晴')
  })

  it('P2-1：事件无 conversation_id 时是 no-op（不污染当前视图）', () => {
    expect(() => streamingEventToStore({ type: 'token', delta: 'x' })).not.toThrow()
    const c1len = messagesStore.get().byConv['c1'].length
    expect(c1len).toBe(1)
  })

  it('P2-1：不同会话的事件互不混流', () => {
    streamingEventToStore({ type: 'token', delta: 'A会话', conversation_id: 'c1' })
    appendMessage('c2', { id: 'm2', role: 'main', content: 'B会话首条', ts: 2 })
    const c1msgs = messagesStore.get().byConv['c1']
    const c2msgs = messagesStore.get().byConv['c2']
    expect(c1msgs[c1msgs.length - 1]?.content).toBe('A会话')
    expect(c2msgs[c2msgs.length - 1]?.content).toBe('B会话首条')
  })

  it('P2-1：switchConversation 不打断旧会话流式（切走后增量继续累积原消息，不拆条）', () => {
                              
    startStreamingMessage('c1', { seg_id: 'seg-1', role: 'main' })
    streamingEventToStore({ type: 'reasoning', seg_id: 'seg-1', delta: '思考', conversation_id: 'c1' })
    switchConversation('c2')
                                    
    let c1 = messagesStore.get().byConv['c1']
    expect(c1[c1.length - 1]?.streaming).toBe(true)
                                          
    streamingEventToStore({ type: 'token', delta: '正文', conversation_id: 'c1' })
    doneEventToStore({ type: 'done', content: '最终正文', conversation_id: 'c1' })
    c1 = messagesStore.get().byConv['c1']
    const mains = c1.filter((m) => m.role === 'main')
    expect(mains.length).toBe(1)                          
    expect(mains[0].content).toBe('最终正文')
    expect(mains[0].streaming).toBe(false)
    expect(mains[0].flow?.[0]).toMatchObject({ kind: 'thinking', segId: 'seg-1' })
                
    expect(messagesStore.get().byConv['c2'] ?? []).toEqual([])
  })

  it('P2-2：restoreConversationMessages 重建消息流（含角色归一）', () => {
    restoreConversationMessages('c1', [
      { id: 101, role: 'user', content: '需求', msg_type: 'normal' },
      { id: 102, role: 'assistant', content: '方案', msg_type: 'normal' },
      { id: 103, role: 'assistant', content: '评审', msg_type: 'delegate', speaker: 'inspector' },
    ])
    const rows = messagesStore.get().byConv['c1'].filter((m) => m.id === '101' || m.id === '102' || m.id === '103')
    expect(rows.find((r) => r.id === '101')?.role).toBe('user')
    expect(rows.find((r) => r.id === '102')?.role).toBe('main')
    expect(rows.find((r) => r.id === '103')?.role).toBe('inspector')
  })

  it('v3.74：restore 透传 turn_duration_ms（重启后角色标签旁耗时恢复）', () => {
    restoreConversationMessages('c1', [
      { id: 301, role: 'assistant', content: '耗时回复', msg_type: 'normal', turn_duration_ms: 42100 },
      { id: 302, role: 'assistant', content: '无耗时', msg_type: 'normal' },
    ])
    const byId = Object.fromEntries(messagesStore.get().byConv['c1'].map((m) => [m.id, m]))
    expect(byId['301'].turnDurationMs).toBe(42100)
    expect(byId['302'].turnDurationMs).toBeUndefined()
  })

  it('v3.73：restore 过滤 msg_type=summary（自动压缩/折叠摘要不显示在聊天面板）', () => {
    restoreConversationMessages('c1', [
      { id: 201, role: 'user', content: '新需求', msg_type: 'normal' },
      { id: 202, role: 'assistant', content: '新回复', msg_type: 'normal' },
      { id: 203, role: 'system', content: '【压缩摘要】旧对话要点……', msg_type: 'summary' },
      { id: 204, role: 'assistant', content: '旧内容归档', msg_type: 'archived' },
    ])
    const ids = messagesStore.get().byConv['c1'].map((m) => m.id)
    expect(ids).toContain('201')
    expect(ids).toContain('202')
    expect(ids).not.toContain('203') // summary 摘要行不渲染
    expect(ids).toContain('204') // archived 原文保留（恢复完整对话视图）
  })

  it('无流式消息时 streamingEvent 是 no-op（不崩溃）', () => {
    messagesStore.set({ byConv: { c1: [] } })
    expect(() => streamingEventToStore({ type: 'token', delta: 'x', conversation_id: 'c1' })).not.toThrow()
  })
})

