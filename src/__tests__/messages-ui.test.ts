                                                       
                                                                          
                                                           
import { beforeEach, describe, expect, it } from 'vitest'
import {
  appendCardMessage,
  doneEventToStore,
  endThinkingSeg,
  messagesStore,
  noticeEventToStore,
  restoreConversationMessages,
  startStreamingMessage,
  streamingEventToStore,
  toolEventToStore,
} from '../store/messages'
import { subtaskEventToStore, subtasksStore } from '../store/subtasks'

beforeEach(() => {
  messagesStore.set({ byConv: {} })
})

describe('appendCardMessage（Phase B 卡片事件写入消息流）', () => {
  it('追加带 card/cardId 的消息到指定会话', () => {
    appendCardMessage('c1', 'subtask', 't1', '子任务启动：x')
    const msgs = messagesStore.get().byConv['c1']
    expect(msgs).toHaveLength(1)
    expect(msgs[0].card).toBe('subtask')
    expect(msgs[0].cardId).toBe('t1')
    expect(msgs[0].content).toBe('子任务启动：x')
    expect(msgs[0].role).toBe('system')
  })

  it('convId 为空时忽略（无会话 id 事件不污染视图）', () => {
    appendCardMessage('', 'review', 'plan', 'x')
    expect(messagesStore.get().byConv['']).toBeUndefined()
    expect(Object.keys(messagesStore.get().byConv)).toHaveLength(0)
  })

  it('不同卡片类型不互相覆盖（顺序追加）', () => {
    appendCardMessage('c1', 'subtask', 't1', 'a')
    appendCardMessage('c1', 'test', 't1', 'b') // 同名 cardId 不同 card 也追加
    expect(messagesStore.get().byConv['c1']).toHaveLength(2)
  })
})

describe('noticeEventToStore（Phase C：emoji → kind 徽标）', () => {
  it('error 消息：去 emoji 前缀 + 带 kind=error', () => {
    noticeEventToStore({ type: 'error', content: '出错了', conversation_id: 'c1' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.content).toBe('出错了')
    expect(m.content).not.toContain('⚠️')
    expect(m.kind).toBe('error')
  })

  it('busy 消息：kind=busy，无 ⏳ 前缀', () => {
    noticeEventToStore({ type: 'busy', message: '处理中', conversation_id: 'c1' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.kind).toBe('busy')
    expect(m.content).toBe('处理中')
  })

  it('manual_fold_result 摘要：kind=fold，无 🧹 前缀', () => {
    noticeEventToStore({ type: 'manual_fold_result', summary: '折叠完成', folded: 3, conversation_id: 'c1' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.kind).toBe('fold')
    expect(m.content).toContain('折叠 3 条')
    expect(m.content).not.toContain('🧹')
  })

  it('advice：kind=advice，fallback 来源保留「系统提示：」前缀', () => {
    noticeEventToStore({ type: 'advice', message: '注意风险', source: 'fallback', conversation_id: 'c1' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.kind).toBe('advice')
    expect(m.content).toBe('系统提示：注意风险')
    expect(m.content).not.toContain('💬')
  })

  it('空内容不落库（防空白 system 气泡）', () => {
    noticeEventToStore({ type: 'busy', message: '', conversation_id: 'c1' })
    noticeEventToStore({ type: 'error', content: undefined, conversation_id: 'c1' })
    expect(messagesStore.get().byConv['c1']).toBeUndefined()
  })
})

describe('doneEventToStore speaker（v3.52：指定角色发言归属）', () => {
  it('done 带 speaker=expert → 流式占位消息定稿为 expert（修复显示「大哥」）', () => {
    startStreamingMessage('c1', { seg_id: 's1', role: 'expert' })
    let msgs = messagesStore.get().byConv['c1']
    expect(msgs).toHaveLength(1)
    expect(msgs[0].role).toBe('expert') // reasoning_start 携带 role → 占位即按角色
    expect(msgs[0].streaming).toBe(true)
    doneEventToStore({ type: 'done', content: '专家回复', conversation_id: 'c1', speaker: 'expert' })
    msgs = messagesStore.get().byConv['c1']
    expect(msgs).toHaveLength(1)               
    expect(msgs[0].role).toBe('expert')
    expect(msgs[0].content).toBe('专家回复')
    expect(msgs[0].streaming).toBe(false)
  })

  it('done 带 speaker 但占位消息 role 为 main（reasoning_start 缺失）→ 定稿时校准为专家', () => {
    startStreamingMessage('c1') // 无 role（token 先到）→ 占位 main
    expect(messagesStore.get().byConv['c1'][0].role).toBe('main')
    doneEventToStore({ type: 'done', content: '校准后专家', conversation_id: 'c1', speaker: 'expert' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.role).toBe('expert')
    expect(m.content).toBe('校准后专家')
  })

  it('done 无 speaker（旧后端）→ 定稿为 main，行为不变', () => {
    startStreamingMessage('c1')
    doneEventToStore({ type: 'done', content: '大哥回复', conversation_id: 'c1' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.role).toBe('main')
    expect(m.content).toBe('大哥回复')
    expect(m.streaming).toBe(false)
  })

  it('新前端+旧后端（占位已按角色、done 无 speaker）→ 保留占位角色不回退大哥', () => {
    startStreamingMessage('c1', { seg_id: 's1', role: 'expert' })
    doneEventToStore({ type: 'done', content: '专家回复', conversation_id: 'c1' }) // 无 speaker
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.role).toBe('expert') // 缺省时保留占位角色，不得回退 main
    expect(m.content).toBe('专家回复')
  })

  it('无流式消息时新建消息并带 speaker 角色', () => {
    doneEventToStore({ type: 'done', content: '评审结论', conversation_id: 'c1', speaker: 'inspector' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.role).toBe('inspector')
    expect(m.content).toBe('评审结论')
  })
})

describe('doneEventToStore images（生图：本轮生成图片随 done 事件到达）', () => {
  it('done 带 images → 流式消息定稿时附加 images', () => {
    startStreamingMessage('c1')
    doneEventToStore({
      type: 'done',
      content: '图片已生成',
      conversation_id: 'c1',
      images: ['uploads/c1/abc.png'],
    })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.images).toEqual(['uploads/c1/abc.png'])
    expect(m.streaming).toBe(false)
  })

  it('done 无流式消息新建时同样附加 images', () => {
    doneEventToStore({
      type: 'done',
      content: '图片已生成',
      conversation_id: 'c1',
      images: ['uploads/c1/a.png', 'uploads/c1/b.png'],
    })
    expect(messagesStore.get().byConv['c1'][0].images).toEqual(['uploads/c1/a.png', 'uploads/c1/b.png'])
  })

  it('done 不带 images → 不设置字段（兼容旧后端）', () => {
    startStreamingMessage('c1')
    doneEventToStore({ type: 'done', content: '普通回复', conversation_id: 'c1' })
    expect(messagesStore.get().byConv['c1'][0].images).toBeUndefined()
  })
})

describe('startStreamingMessage 角色校准（v3.9x：思考中即显示对应角色，不闪「大哥」）', () => {
  it('发送时预建 main 占位 → reasoning_start 带 seg_id+role=expert → 占位角色立即校准为 expert', () => {
    startStreamingMessage('c1') // App.tsx 发送时预建（无角色）
    expect(messagesStore.get().byConv['c1'][0].role).toBe('main')
    startStreamingMessage('c1', { seg_id: 's1', role: 'expert' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.role).toBe('expert') // 思考中标签即专家，不再等 done
    expect(m.streaming).toBe(true)
    expect(m.flow?.[0]).toMatchObject({ kind: 'thinking', segId: 's1', role: 'expert' })
  })

  it('占位 main → reasoning_start 带 role=expert 无 seg_id → 角色校准为 expert', () => {
    startStreamingMessage('c1')
    startStreamingMessage('c1', { role: 'expert' })
    expect(messagesStore.get().byConv['c1'][0].role).toBe('expert')
  })

  it('占位 main → reasoning_start role=main → 保持 main（大哥轮不受影响）', () => {
    startStreamingMessage('c1')
    startStreamingMessage('c1', { seg_id: 's1', role: 'main' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.role).toBe('main')
    expect(m.flow).toHaveLength(1)
  })

  it('占位已 expert → 再来 role=expert 的新思考段 → 保持 expert 且追加段', () => {
    startStreamingMessage('c1', { seg_id: 's1', role: 'expert' })
    startStreamingMessage('c1', { seg_id: 's2', role: 'expert' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.role).toBe('expert')
    expect(m.flow).toHaveLength(2)
  })

  it('思考段与思考段之间有正文 → 轮次边界不合并（真实多轮保持分块）', () => {
    startStreamingMessage('c1', { seg_id: 's1', role: 'main' })
    streamingEventToStore({ type: 'reasoning', conversation_id: 'c1', seg_id: 's1', delta: '第一轮思考' })
    streamingEventToStore({ type: 'token', conversation_id: 'c1', delta: '第一轮正文' })
    startStreamingMessage('c1', { seg_id: 's2', role: 'main' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.flow).toHaveLength(3)
    expect(m.flow?.[0]).toMatchObject({ kind: 'thinking', segId: 's1', done: true })
    expect(m.flow?.[1]).toMatchObject({ kind: 'text' })
    expect(m.flow?.[2]).toMatchObject({ kind: 'thinking', segId: 's2' })
  })

  it('校准为 expert 后 done 无 speaker（旧后端）→ 保留 expert 不回退大哥', () => {
    startStreamingMessage('c1')
    startStreamingMessage('c1', { seg_id: 's1', role: 'expert' })
    doneEventToStore({ type: 'done', content: '专家回复', conversation_id: 'c1' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.role).toBe('expert')
    expect(m.streaming).toBe(false)
  })
})

describe('v3.67 耗时标注数据（turn/思考段/工具/子任务）', () => {
  beforeEach(() => {
    subtasksStore.set({ byId: {}, order: [] })
  })

  it('done 带 turn_duration_ms → 流式消息透传 turnDurationMs', () => {
    startStreamingMessage('c1')
    doneEventToStore({ type: 'done', content: '完成', conversation_id: 'c1', turn_duration_ms: 42100 })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.turnDurationMs).toBe(42100)
  })

  it('done 无流式消息新建时同样透传 turnDurationMs', () => {
    doneEventToStore({ type: 'done', content: '完成', conversation_id: 'c1', turn_duration_ms: 1500 })
    expect(messagesStore.get().byConv['c1'][0].turnDurationMs).toBe(1500)
  })

  it('done 不带 turn_duration_ms → 不设置字段（兼容旧后端）', () => {
    startStreamingMessage('c1')
    doneEventToStore({ type: 'done', content: '完成', conversation_id: 'c1' })
    expect(messagesStore.get().byConv['c1'][0].turnDurationMs).toBeUndefined()
  })

  it('reasoning_end 闭合思考段 → 段带 durationMs', () => {
    startStreamingMessage('c1', { seg_id: 's1', role: 'main' })
    endThinkingSeg('c1', 's1')
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.flow?.[0].done).toBe(true)
    expect(m.flow?.[0].durationMs).toBeGreaterThanOrEqual(0)
  })

  it('工具 running→done → 条目带 durationMs', () => {
    toolEventToStore({ type: 'tool_event', name: 'bash', status: 'running', tool_call_id: 't1', conversation_id: 'c1' })
    toolEventToStore({ type: 'tool_event', name: 'bash', status: 'done', tool_call_id: 't1', conversation_id: 'c1' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.tools?.[0].status).toBe('done')
    expect(m.tools?.[0].durationMs).toBeGreaterThanOrEqual(0)
  })

  it('子任务终态 → 条目带 durationMs', () => {
    subtaskEventToStore({
      type: 'subtask_start',
      task_id: 'x1',
      title: '任务',
      conversation_id: 'c1',
      parent_conv_id: 'c1',
    })
    subtaskEventToStore({ type: 'subtask_done', task_id: 'x1', result_summary: 'ok' })
    const st = subtasksStore.get().byId['x1']
    expect(st.status).toBe('success')
    expect(st.durationMs).toBeGreaterThanOrEqual(0)
  })
})

describe('doneEventToStore speaker=system（协作引擎通知以系统身份展示）', () => {
  it('流式消息有内容 + done(system) → 原消息按原角色定稿保留内容，另追加 system 通知', () => {
    startStreamingMessage('c1', { role: 'expert' })
    streamingEventToStore({ type: 'token', conversation_id: 'c1', delta: '专家产出' })
    doneEventToStore({ type: 'done', content: '阶段执行失败：boom', conversation_id: 'c1', speaker: 'system' })
    const msgs = messagesStore.get().byConv['c1']
    expect(msgs).toHaveLength(2)
    expect(msgs[0].role).toBe('expert')
    expect(msgs[0].content).toBe('专家产出')
    expect(msgs[0].streaming).toBe(false)
    expect(msgs[1].role).toBe('system')
    expect(msgs[1].content).toBe('阶段执行失败：boom')
  })

  it('前一条已定稿 + done(system) → 直接追加 system 通知（停靠汇报场景）', () => {
    startStreamingMessage('c1', { role: 'expert' })
    streamingEventToStore({ type: 'token', conversation_id: 'c1', delta: '专家产出' })
    doneEventToStore({ type: 'done', content: '专家产出', conversation_id: 'c1', speaker: 'expert' })
    doneEventToStore({ type: 'done', content: '第 1/4 步已完成', conversation_id: 'c1', speaker: 'system' })
    const msgs = messagesStore.get().byConv['c1']
    expect(msgs).toHaveLength(2)
    expect(msgs[0].role).toBe('expert')
    expect(msgs[0].streaming).toBe(false)
    expect(msgs[1].role).toBe('system')
    expect(msgs[1].content).toBe('第 1/4 步已完成')
  })

  it('空占位 + done(system) → 占位原位转为 system 消息', () => {
    startStreamingMessage('c1', { role: 'expert' })
    doneEventToStore({ type: 'done', content: '任务验收未通过', conversation_id: 'c1', speaker: 'system' })
    const msgs = messagesStore.get().byConv['c1']
    expect(msgs).toHaveLength(1)
    expect(msgs[0].role).toBe('system')
    expect(msgs[0].content).toBe('任务验收未通过')
    expect(msgs[0].streaming).toBe(false)
  })
})

describe('role_switch 与工具事件（协作阶段角色预切换）', () => {
  it('role_switch 到达 → main 占位立即校准为执行角色', () => {
    startStreamingMessage('c1')
    startStreamingMessage('c1', { role: 'expert' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.role).toBe('expert')
    expect(m.streaming).toBe(true)
  })

  it('expert 流式消息存在时 tool_event 挂到该消息而不是丢弃', () => {
    startStreamingMessage('c1', { role: 'expert' })
    toolEventToStore({ type: 'tool_event', name: 'file_read', status: 'running', tool_call_id: 't1', conversation_id: 'c1' })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.role).toBe('expert')
    expect(m.tools).toHaveLength(1)
    expect(m.tools![0].name).toBe('file_read')
  })
})

describe('restoreConversationMessages speaker=system 映射', () => {
  it('speaker=system 的 assistant 行恢复为 system 消息，expert 行不受影响', () => {
    restoreConversationMessages('c1', [
      { id: 'm1', role: 'assistant', speaker: 'system', content: '停靠通知', ts: 1 },
      { id: 'm2', role: 'assistant', speaker: 'expert', content: '专家产出', ts: 2 },
    ])
    const msgs = messagesStore.get().byConv['c1']
    expect(msgs[0].role).toBe('system')
    expect(msgs[1].role).toBe('expert')
  })
})

describe('restoreConversationMessages images/attachments（切换会话后附件恢复）', () => {
  it('后端行 images 为数组（memory 层已解析）→ 恢复后保留', () => {
    restoreConversationMessages('c1', [
      { id: '1', role: 'user', content: '看图', ts: 1, images: ['uploads/c1/a.png'] },
    ])
    expect(messagesStore.get().byConv['c1'][0].images).toEqual(['uploads/c1/a.png'])
  })

  it('后端行 images 为 JSON 字符串（旧形态）→ 仍能解析', () => {
    restoreConversationMessages('c1', [
      { id: '1', role: 'user', content: '看图', ts: 1, images: '["uploads/c1/a.png"]' },
    ])
    expect(messagesStore.get().byConv['c1'][0].images).toEqual(['uploads/c1/a.png'])
  })

  it('images 为空数组或缺失 → 不设置字段', () => {
    restoreConversationMessages('c1', [
      { id: '1', role: 'user', content: '无图', ts: 1, images: [] },
      { id: '2', role: 'user', content: '无图2', ts: 2 },
    ])
    const msgs = messagesStore.get().byConv['c1']
    expect(msgs[0].images).toBeUndefined()
    expect(msgs[1].images).toBeUndefined()
  })

  it('后端行 attachments 为数组 → 恢复后保留', () => {
    restoreConversationMessages('c1', [
      {
        id: '1',
        role: 'user',
        content: '附件',
        ts: 1,
        attachments: [{ name: 'a.txt', path: 'E:\\a.txt' }],
      },
    ])
    expect(messagesStore.get().byConv['c1'][0].attachments).toEqual([{ name: 'a.txt', path: 'E:\\a.txt' }])
  })
})

describe('doneEventToStore flow 尾部（流中断提示并入 flow text 段）', () => {
  it('done 的 content 比流式 text 段多出尾部提示 → 并回最后一个 text 段', () => {
    startStreamingMessage('c1', { seg_id: 's1', role: 'main' })
    streamingEventToStore({ type: 'token', conversation_id: 'c1', delta: '已输出的正文' })
    doneEventToStore({
      type: 'done',
      content: '已输出的正文\n\n流输出中断，请稍后重试',
      conversation_id: 'c1',
    })
    const m = messagesStore.get().byConv['c1'][0]
    expect(m.content).toBe('已输出的正文\n\n流输出中断，请稍后重试')
    const textSegs = (m.flow ?? []).filter((s) => s.kind === 'text')
    expect(textSegs[textSegs.length - 1].text).toBe('已输出的正文\n\n流输出中断，请稍后重试')
  })

  it('done 的 content 与流式 text 段一致 → flow 原样不动', () => {
    startStreamingMessage('c1', { seg_id: 's1', role: 'main' })
    streamingEventToStore({ type: 'token', conversation_id: 'c1', delta: '正常正文' })
    doneEventToStore({ type: 'done', content: '正常正文', conversation_id: 'c1' })
    const m = messagesStore.get().byConv['c1'][0]
    const textSegs = (m.flow ?? []).filter((s) => s.kind === 'text')
    expect(textSegs).toHaveLength(1)
    expect(textSegs[0].text).toBe('正常正文')
  })
})
