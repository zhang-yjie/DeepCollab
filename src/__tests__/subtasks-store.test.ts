import { beforeEach, describe, expect, it } from 'vitest'
import { formatDuration, subtasksStore, subtaskEventToStore } from '../store/subtasks'

const TASK = 'aabbccddeeff'

function start(): void {
  subtaskEventToStore({
    type: 'subtask_start',
    task_id: TASK,
    title: '读文件',
    role: 'subtask',
    parent_conv_id: 'main',
    conv_id: 'child-1',
  })
}

function item() {
  return subtasksStore.get().byId[TASK]
}

describe('subtaskEventToStore（终态一致性，v3.91）', () => {
  beforeEach(() => {
    subtasksStore.set({ byId: {}, order: [] })
  })

  it('subtask_error 后收到 subtask_done → 状态 success 且 error 清空（中间报错不残留）', () => {
    start()
    subtaskEventToStore({ type: 'subtask_error', task_id: TASK, error: 'LLM 流式错误' })
    expect(item().status).toBe('failed')
    expect(item().error).toContain('流式错误')

    subtaskEventToStore({ type: 'subtask_done', task_id: TASK, result_summary: '结果摘要' })
    expect(item().status).toBe('success')
    expect(item().error).toBe('')
    expect(item().resultSummary).toBe('结果摘要')
  })

  it('done 后收到 subtask_resume → 状态回到 running（续跑窗口如实展示）', () => {
    start()
    subtaskEventToStore({ type: 'subtask_done', task_id: TASK, result_summary: 'r' })
    expect(item().status).toBe('success')

    subtaskEventToStore({ type: 'subtask_resume', task_id: TASK })
    expect(item().status).toBe('running')
  })

  it('done 后收到 subtask_token 不改变 success 状态（回归）', () => {
    start()
    subtaskEventToStore({ type: 'subtask_done', task_id: TASK, result_summary: 'r' })
    subtaskEventToStore({ type: 'subtask_token', task_id: TASK, content: '增量' })
    expect(item().status).toBe('success')
  })

  it('subtask_extension 事件不影响已完成状态（前端不处理延期事件，终态以后端为准）', () => {
    start()
    subtaskEventToStore({ type: 'subtask_done', task_id: TASK, result_summary: 'r' })
    subtaskEventToStore({
      type: 'subtask_extension',
      task_id: TASK,
      data: { status: 'running', progress: '已读3个', estimate_s: 120 },
    })
    expect(item().status).toBe('success')
  })

  it('未知 task_id 的终态事件被忽略（不新建卡片）', () => {
    subtaskEventToStore({ type: 'subtask_done', task_id: '000000000000', result_summary: 'x' })
    expect(subtasksStore.get().order).toHaveLength(0)
  })

  it('subtask_progress 心跳更新 lastProgress 且不改变运行状态', () => {
    start()
    subtaskEventToStore({
      type: 'subtask_progress',
      task_id: TASK,
      elapsed_s: 42.5,
      iteration: 2,
      last_tool: 'file_read',
      last_tool_status: 'done',
    })
    expect(item().status).toBe('running')
    expect(item().lastProgress?.elapsed_s).toBe(42.5)
    expect(item().lastProgress?.last_tool).toBe('file_read')
  })

  it('subtask_progress 心跳写入当前工具、参数与预算（面板显示「正在执行什么」）', () => {
    start()
    subtaskEventToStore({
      type: 'subtask_progress',
      task_id: TASK,
      elapsed_s: 120,
      iteration: 4,
      last_tool: 'command',
      last_tool_status: 'done',
      current_tool: 'command',
      current_args: 'command=pytest -q',
      current_elapsed_s: 12,
      execution_timeout_s: 900,
      started_at: Date.now() / 1000,
    })
    const it0 = item()
    expect(it0.currentTool).toBe('command')
    expect(it0.currentArgs).toBe('command=pytest -q')
    expect(it0.currentStartedAt).toBeGreaterThan(0)
    expect(it0.lastProgress?.budget_s).toBe(900)
    expect(it0.lastProgress?.iteration).toBe(4)
  })

  it('running 的 tool_event 立即写入当前工具，done 后清空', () => {
    start()
    subtaskEventToStore({
      type: 'subtask_tool_event',
      task_id: TASK,
      name: 'command',
      status: 'running',
      tool_call_id: 'c1',
      arguments_summary: 'command=pytest -q',
    })
    expect(item().currentTool).toBe('command')
    expect(item().currentArgs).toBe('command=pytest -q')
    expect(item().currentStartedAt).toBeGreaterThan(0)

    subtaskEventToStore({
      type: 'subtask_tool_event',
      task_id: TASK,
      name: 'command',
      status: 'done',
      tool_call_id: 'c1',
    })
    expect(item().currentTool).toBe('')
    expect(item().currentArgs).toBe('')
    expect(item().currentStartedAt).toBe(0)
  })

  it('心跳不带当前工具时不覆盖 tool_event 已写入的值', () => {
    start()
    subtaskEventToStore({
      type: 'subtask_tool_event',
      task_id: TASK,
      name: 'file_read',
      status: 'running',
      tool_call_id: 'c2',
      arguments_summary: 'path=a.ts',
    })
    subtaskEventToStore({
      type: 'subtask_progress',
      task_id: TASK,
      elapsed_s: 60,
      current_tool: '',
      current_args: '',
      current_elapsed_s: 0,
    })
    expect(item().currentTool).toBe('file_read')
    expect(item().currentArgs).toBe('path=a.ts')
  })

  it('终态事件清空当前工具（避免终态仍显示正在执行）', () => {
    start()
    subtaskEventToStore({
      type: 'subtask_tool_event',
      task_id: TASK,
      name: 'command',
      status: 'running',
      tool_call_id: 'c3',
      arguments_summary: 'command=dir',
    })
    subtaskEventToStore({ type: 'subtask_done', task_id: TASK, result_summary: 'r' })
    expect(item().currentTool).toBe('')
    expect(item().currentStartedAt).toBe(0)
  })

  it('subtask_reasoning 增量累积到 thinking 且不改变运行状态', async () => {
    start()
    subtaskEventToStore({ type: 'subtask_reasoning', task_id: TASK, content: '先看' })
    subtaskEventToStore({ type: 'subtask_reasoning', task_id: TASK, content: '目录结构' })
    await new Promise((r) => setTimeout(r, 150))
    expect(item().thinking).toBe('先看目录结构')
    expect(item().status).toBe('running')
    expect(item().content).toBe('')
  })

  it('subtask_reasoning 带 reset 时清空上一轮思考（同批到达也只保留最新一轮）', async () => {
    start()
    subtaskEventToStore({ type: 'subtask_reasoning', task_id: TASK, content: '第一轮思考' })
    await new Promise((r) => setTimeout(r, 150))
    expect(item().thinking).toBe('第一轮思考')

    subtaskEventToStore({ type: 'subtask_reasoning', task_id: TASK, reset: true, content: '' })
    subtaskEventToStore({ type: 'subtask_reasoning', task_id: TASK, content: '第二轮思考' })
    await new Promise((r) => setTimeout(r, 150))
    expect(item().thinking).toBe('第二轮思考')
  })

  it('未知 task_id 的 subtask_reasoning 被忽略（不新建卡片）', async () => {
    subtaskEventToStore({ type: 'subtask_reasoning', task_id: '000000000000', content: 'x' })
    await new Promise((r) => setTimeout(r, 150))
    expect(subtasksStore.get().order).toHaveLength(0)
  })

  it('formatDuration 格式化秒/分/时', () => {
    expect(formatDuration(0)).toBe('0s')
    expect(formatDuration(45)).toBe('45s')
    expect(formatDuration(60)).toBe('1m')
    expect(formatDuration(252)).toBe('4m12s')
    expect(formatDuration(3600)).toBe('1h')
    expect(formatDuration(5400)).toBe('1h30m')
    expect(formatDuration(undefined)).toBe('—')
  })
})
