// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { FlowPanel } from '../components/FlowPanel'
import { pipelineStore } from '../store/pipeline'
import { sessionStore } from '../store/session'
import { messagesStore } from '../store/messages'
import { subtasksStore } from '../store/subtasks'

vi.mock('../hooks/ws-manager', () => ({ send: vi.fn() }))

const ROLE_META = { provider_id: 'deepseek', model: 'deepseek-v4', api_format: 'chat_completions' }
const ALL_META: Record<string, typeof ROLE_META> = {
  main: ROLE_META,
  expert: ROLE_META,
  worker: ROLE_META,
  subtask: ROLE_META,
  inspector: ROLE_META,
}

const TURNS = [
  { id: '101', snippet: '修复登录接口的 Bug' },
  { id: '202', snippet: '给右侧工具栏加搜索框' },
  { id: '303', snippet: '整理打包脚本说明' },
]

beforeEach(() => {
  act(() => {
    sessionStore.set({
      flowCollapsed: false,
      flowTab: 'prop',
      flowByConv: {},
      activeConvId: 'conv-search-test',
      activeThinkingSegIds: [],
      roleMeta: ALL_META,
    })
    pipelineStore.set({ running: false, activeRole: 'main', confirm: null, planList: [] })
    messagesStore.set({ byConv: {} })
    subtasksStore.set({ byId: {}, order: [] })
  })
})

afterEach(() => {
  cleanup()
})

function openConvTab() {
  fireEvent.click(screen.getByRole('tab', { name: /对话/ }))
}

function typeSearch(value: string) {
  fireEvent.change(screen.getByLabelText('搜索对话'), { target: { value } })
}

function findTurnTitle(text: string) {
  return Array.from(document.querySelectorAll('.pl-usermsgs .pl-sub-title')).find(
    (el) => el.textContent === text,
  )
}

describe('FlowPanel 对话页签搜索', () => {
  it('搜索框只在对话页签渲染，初始为空', () => {
    render(<FlowPanel turnIndex={TURNS} />)
    expect(screen.queryByLabelText('搜索对话')).toBeNull()
    openConvTab()
    expect((screen.getByLabelText('搜索对话') as HTMLInputElement).value).toBe('')
    expect(screen.getByText('修复登录接口的 Bug')).toBeTruthy()
  })

  it('输入关键词后只显示命中的轮次，大小写不敏感', () => {
    render(
      <FlowPanel
        turnIndex={[
          { id: '1', snippet: 'Fix Login Bug' },
          { id: '2', snippet: '无关内容' },
        ]}
      />,
    )
    openConvTab()
    typeSearch('login')
    expect(findTurnTitle('Fix Login Bug')).toBeTruthy()
    expect(findTurnTitle('无关内容')).toBeFalsy()
  })

  it('多个关键词以空格分隔取交集', () => {
    render(
      <FlowPanel
        turnIndex={[
          { id: '1', snippet: '给右侧工具栏加搜索' },
          { id: '2', snippet: '右侧面板样式调整' },
          { id: '3', snippet: '搜索后端索引' },
        ]}
      />,
    )
    openConvTab()
    typeSearch('右侧 搜索')
    expect(findTurnTitle('给右侧工具栏加搜索')).toBeTruthy()
    expect(findTurnTitle('右侧面板样式调整')).toBeFalsy()
    expect(findTurnTitle('搜索后端索引')).toBeFalsy()
    expect(screen.getByText('1/3')).toBeTruthy()
  })

  it('无命中显示「无匹配的对话」占位', () => {
    render(<FlowPanel turnIndex={TURNS} />)
    openConvTab()
    typeSearch('不存在的关键词zzz')
    expect(screen.getByText('无匹配的对话')).toBeTruthy()
    expect(screen.queryByText('修复登录接口的 Bug')).toBeNull()
    expect(screen.getByText('0/3')).toBeTruthy()
  })

  it('Esc 清空搜索词并恢复全部轮次', () => {
    render(<FlowPanel turnIndex={TURNS} />)
    openConvTab()
    typeSearch('打包')
    expect(screen.queryByText('修复登录接口的 Bug')).toBeNull()
    fireEvent.keyDown(screen.getByLabelText('搜索对话'), { key: 'Escape' })
    expect((screen.getByLabelText('搜索对话') as HTMLInputElement).value).toBe('')
    expect(screen.getByText('修复登录接口的 Bug')).toBeTruthy()
    expect(screen.getByText('整理打包脚本说明')).toBeTruthy()
  })

  it('命中片段以 mark.pl-hit 高亮', () => {
    render(<FlowPanel turnIndex={[{ id: '9', snippet: '给右侧工具栏加搜索框' }]} />)
    openConvTab()
    typeSearch('搜索')
    const hits = document.querySelectorAll('.pl-usermsgs mark.pl-hit')
    expect(hits).toHaveLength(1)
    expect(hits[0].textContent).toBe('搜索')
  })

  it('切换会话后清空搜索词', () => {
    render(<FlowPanel turnIndex={TURNS} />)
    openConvTab()
    typeSearch('打包')
    expect(screen.queryByText('修复登录接口的 Bug')).toBeNull()
    act(() => sessionStore.set({ activeConvId: 'conv-other' }))
    expect((screen.getByLabelText('搜索对话') as HTMLInputElement).value).toBe('')
    expect(screen.getByText('修复登录接口的 Bug')).toBeTruthy()
  })
})
