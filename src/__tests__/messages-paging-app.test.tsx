// @vitest-environment jsdom
// 消息区分页加载 App 级集成测试：
// 首屏拉最近一页（10 行）→ 窗口为最近 5 轮 → 滚动到顶拉更早一页（顶部转圈、无文字）→ 窗口向上扩展并保留原头部轮次（恒 5 轮不累积）。
// 上翻后滚到窗口底部触发向下补页（after_id）加载更新轮次并跟随贴底；发送消息自动回最新；has_more=false 后停止向上请求。
// 迷你地图点位 = 展示区消息组数（1 组 = 1 轮，不含全量索引）；右侧「对话」页签仍全量展示索引轮次。
import { afterEach, beforeEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from '../App'
import { sessionStore, setRunningConvId } from '../store/session'
import { appendMessage, messagesStore, clearConversationMessages, setConvHasMore, getConvHasMore } from '../store/messages'

type Json = Record<string, unknown>

vi.setConfig({ testTimeout: 30000 })

const page = (from: number, to: number, hasMore: boolean): Json => ({
  conv_id: 'conv-paging',
  messages: Array.from({ length: to - from + 1 }, (_, i) => ({
    id: from + i,
    role: 'user',
    content: `消息${from + i}`,
    msg_type: 'normal',
    source: 'direct',
    speaker: 'user',
  })),
  has_more: hasMore,
  mode: '',
  gate: '',
  cost_total: 0,
})

const jsonResponse = (payload: Json) => ({ ok: true, json: async () => payload })

let messagesCalls: string[] = []
let olderDeferred: { cursor: number; payload: Json; resolve: (r: ReturnType<typeof jsonResponse>) => void } | null = null
let olderForceHasMore: boolean | null = null
let failAround = false
let indexCalls = 0
let indexFailFirst = 0
let extraTurns: Array<{ id: number; snippet: string }> = []
let contextClearCalls = 0
let collabStatusCalls = 0

vi.mock('../api', () => ({
  apiFetch: vi.fn(async (path: string) => {
    if (path.includes('/messages/index')) {
      indexCalls++
      if (indexCalls <= indexFailFirst) return { ok: false, status: 500, json: async () => ({}) }
      return jsonResponse({
        conv_id: 'conv-paging',
        turns: [
          { id: 25, snippet: '更早的提问（未加载）' },
          ...Array.from({ length: 10 }, (_, i) => ({ id: 41 + i, snippet: `消息${41 + i}` })),
          ...extraTurns,
        ],
      })
    }
    if (path.includes('/context')) {
      contextClearCalls++
      return jsonResponse({ ok: true })
    }
    if (path.includes('/collab/status')) {
      collabStatusCalls++
      return jsonResponse({ ok: true, active: false })
    }
    if (path.includes('/messages')) {
      messagesCalls.push(path)
      if (path.includes('around_id=')) {
        if (failAround) return jsonResponse({ error: 'boom' })
        return jsonResponse(page(20, 29, true))
      }
      if (path.includes('before_id=')) {
        const before = Number(new URLSearchParams(path.split('?')[1] || '').get('before_id') || 0)
        const end = before - 1
        const start = Math.max(1, end - 9)
        const payload = page(start, end, olderForceHasMore ?? start > 1)
        if (olderForceHasMore != null) return jsonResponse(payload)
        return new Promise((resolve) => {
          olderDeferred = { cursor: before, payload, resolve: (r) => resolve(r) }
        }) as unknown as ReturnType<typeof jsonResponse>
      }
      if (path.includes('after_id=')) {
        // 数据驱动：全量集为 id 1..50，返回 id>after_id 的前 10 条；到底返回空页
        const after = Number(new URLSearchParams(path.split('?')[1] || '').get('after_id') || 0)
        const start = after + 1
        if (start > 50) return jsonResponse({ ...page(0, -1, false), messages: [] })
        const end = Math.min(50, start + 9)
        return jsonResponse(page(start, end, false))
      }
      if (path.includes('limit=10')) return jsonResponse(page(41, 50, true))
      return jsonResponse(page(1, 50, false))
    }
    return jsonResponse({})
  }),
}))
vi.mock('../hooks/ws-manager', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  send: vi.fn(),
  getWsStatus: () => 'open',
  subscribeStatus: () => () => undefined,
  subscribeEvent: () => () => undefined,
}))

beforeAll(() => {
  ;(window as unknown as { electronAPI?: Record<string, unknown> }).electronAPI = {
    winIsMaximized: vi.fn(async () => false),
    onMaximizedChanged: vi.fn(() => () => undefined),
    winMinimize: vi.fn(),
    winMaximizeToggle: vi.fn(),
    winClose: vi.fn(),
    logToFile: vi.fn(),
  }
  Element.prototype.scrollTo = Element.prototype.scrollTo || vi.fn()
})

beforeEach(() => {
  messagesCalls = []
  olderDeferred = null
  olderForceHasMore = null
  failAround = false
  indexCalls = 0
  indexFailFirst = 0
  extraTurns = []
  contextClearCalls = 0
  collabStatusCalls = 0
  act(() => {
    messagesStore.set({ byConv: {} })
    clearConversationMessages('conv-paging')
    setConvHasMore('conv-paging', true)
    sessionStore.set({ activeConvId: 'conv-paging' })
  })
})

afterEach(() => {
  cleanup()
})

const groupCount = () => document.querySelectorAll('[data-msg-group]').length
const dotCount = () => document.querySelectorAll('.scroll-nav-dot').length
const userMsgsTabText = () => {
  const el = Array.from(document.querySelectorAll('[role="tab"]')).find((t) =>
    (t.textContent || '').startsWith('对话'),
  )
  return (el?.textContent || '').replace(/\s+/g, '')
}

const resolveOlder = () => {
  const d = olderDeferred
  act(() => { d?.resolve(jsonResponse(d.payload)) })
}

const olderCursor = () => (olderDeferred ? olderDeferred.cursor : null)

const tick = (ms = 180) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })

const panUp = async (chatArea: HTMLElement, times = 1) => {
  for (let i = 0; i < times; i++) {
    chatArea.scrollTop = 0
    fireEvent.scroll(chatArea)
    await tick()
  }
}

const panDown = async (chatArea: HTMLElement, times = 1) => {
  for (let i = 0; i < times; i++) {
    chatArea.scrollTop = chatArea.scrollHeight - chatArea.clientHeight
    fireEvent.scroll(chatArea)
    await tick()
  }
}

const panUpUntil = async (chatArea: HTMLElement, done: () => boolean, max = 24): Promise<boolean> => {
  for (let i = 0; i < max; i++) {
    if (done()) return true
    chatArea.scrollTop = 0
    fireEvent.scroll(chatArea)
    await tick()
  }
  return done()
}

describe('消息区分页加载（App 集成）', () => {
  it('首屏拉最近一页收敛为最近 5 轮；上滚先在已加载数据内逐轮前移，到边界再请求更早一页', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    expect(messagesCalls.some((p) => p.endsWith('/messages?limit=10'))).toBe(true)
    expect(document.querySelector('[data-msg-id="46"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="50"]')).not.toBeNull()

    const chatArea = document.querySelector('.chat-area') as HTMLElement
    Object.defineProperty(chatArea, 'scrollHeight', { value: 5000, configurable: true })
    Object.defineProperty(chatArea, 'clientHeight', { value: 800, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', { value: 0, writable: true, configurable: true })

    // 第 1 次上滚：窗口在已加载的 10 轮内前移一轮（45..49），不请求后端
    await panUp(chatArea)
    expect(groupCount()).toBe(5)
    expect(document.querySelector('[data-msg-id="45"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="49"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="50"]')).toBeNull()
    expect(messagesCalls.some((p) => p.includes('before_id='))).toBe(false)

    // 上滚到已加载边界（41..45）仍不请求
    await panUpUntil(chatArea, () => !!document.querySelector('[data-msg-id="41"]'))
    expect(document.querySelector('[data-msg-id="41"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="45"]')).not.toBeNull()
    expect(messagesCalls.some((p) => p.includes('before_id='))).toBe(false)

    // 边界处继续上滚：请求更早一页，请求期间顶部转圈且无文字
    await panUpUntil(chatArea, () => olderDeferred !== null, 6)
    expect(olderDeferred).not.toBeNull()
    expect(document.querySelector('.older-loading')).toBeTruthy()
    expect(document.querySelector('.older-loading')?.textContent).toBe('')
    expect(olderCursor()).toBe(41)
    expect(messagesCalls.some((p) => p.includes('before_id=41'))).toBe(true)

    resolveOlder()
    // 前插更早一页后窗口前移一轮：40..44，恒 5 轮 5 点位
    await waitFor(() => expect(document.querySelector('[data-msg-id="40"]')).not.toBeNull())
    expect(document.querySelector('[data-msg-id="44"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="45"]')).toBeNull()
    expect(groupCount()).toBe(5)
    expect(dotCount()).toBe(5)
    await waitFor(() => expect(document.querySelector('.older-loading')).toBeFalsy())

    // 更早到底（has_more=false）的页回来后停止请求
    olderForceHasMore = false
    await panUpUntil(chatArea, () => !getConvHasMore('conv-paging'))
    expect(getConvHasMore('conv-paging')).toBe(false)
    const callsBefore = messagesCalls.filter((p) => p.includes('before_id=')).length
    await panUp(chatArea, 4)
    expect(messagesCalls.filter((p) => p.includes('before_id=')).length).toBe(callsBefore)
  })

  it('视口不跳：窗口向上平移一轮时按锚点补偿 scrollTop，原视口首条消息位置不变', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    Object.defineProperty(chatArea, 'scrollHeight', { value: 5000, configurable: true })
    Object.defineProperty(chatArea, 'clientHeight', { value: 800, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', { value: 0, writable: true, configurable: true })

    const ROW_H = 100
    const rect = (top: number, height: number) =>
      ({ top, bottom: top + height, height, left: 0, right: 1000, width: 1000, x: 0, y: top, toJSON: () => ({}) }) as DOMRect
    const origRect = Element.prototype.getBoundingClientRect
    Element.prototype.getBoundingClientRect = function (this: Element) {
      if (this === chatArea) return rect(0, 800)
      if (this.hasAttribute('data-msg-id')) {
        const rows = Array.from(chatArea.querySelectorAll('[data-msg-id]'))
        return rect(rows.indexOf(this) * ROW_H - chatArea.scrollTop, ROW_H)
      }
      return rect(0, 0)
    }
    try {
      // 视口首条消息 46 贴在容器顶部
      const first = chatArea.querySelector('[data-msg-id]') as HTMLElement
      expect(first.getAttribute('data-msg-id')).toBe('46')
      expect(Math.round(first.getBoundingClientRect().top)).toBe(0)

      await panUp(chatArea)

      // 窗口前移到 45..49：新轮在上方插入后按锚点补偿，46 仍贴容器顶部（视口未跳）
      expect(document.querySelector('[data-msg-id="45"]')).not.toBeNull()
      const anchored = document.querySelector('[data-msg-id="46"]') as HTMLElement
      expect(anchored).not.toBeNull()
      expect(chatArea.scrollTop).toBe(ROW_H)
      expect(Math.round(anchored.getBoundingClientRect().top)).toBe(0)
    } finally {
      Element.prototype.getBoundingClientRect = origRect
    }
  })

  it('v3.98 点位与展示区轮次 1:1：点位=窗口消息组数（不含未加载索引轮次），点击定位不请求', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    // 窗口 5 轮（5 条消息各成一组）→ 5 个点位（索引含 11 轮不占位）
    await waitFor(() => expect(dotCount()).toBe(5))
    expect(userMsgsTabText()).toBe('对话11') // 右侧「对话」页签仍全量展示索引
    // 点击点位：目标必在窗口内 → 仅精确滚动，不发 around 请求
    const callsBefore = messagesCalls.length
    fireEvent.click(document.querySelectorAll('.scroll-nav-dot')[0])
    await new Promise((r) => setTimeout(r, 20))
    expect(messagesCalls.length).toBe(callsBefore)
    expect(messagesCalls.some((p) => p.includes('around_id='))).toBe(false)
    expect(document.querySelector('[data-msg-id="46"]')).not.toBeNull()
  })

  it('向下滚逐轮后移：回到最新 5 轮后停止请求，回到最新按钮随跟随态消失', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    Object.defineProperty(chatArea, 'scrollHeight', { value: 5000, configurable: true })
    Object.defineProperty(chatArea, 'clientHeight', { value: 800, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', { value: 0, writable: true, configurable: true })

    // 上滚 2 轮 → 窗口 44..48，退出跟随
    await panUp(chatArea, 2)
    expect(document.querySelector('[data-msg-id="44"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="50"]')).toBeNull()
    expect(document.querySelector('.scroll-bottom-btn')).toBeTruthy()

    // 滚到容器底部：窗口向更新方向逐轮平移，不请求后端
    const callsBefore = messagesCalls.length
    await panDown(chatArea, 4)
    expect(document.querySelector('[data-msg-id="50"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="46"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="45"]')).toBeNull()
    expect(groupCount()).toBe(5)
    expect(messagesCalls.length).toBe(callsBefore)
    // 贴尾后「回到最新」按钮消失
    await waitFor(() => expect(document.querySelector('.scroll-bottom-btn')).toBeFalsy())
  })

  it('向下滚只消费已加载数据，不发起新请求；重复滚动不循环拉取', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    Object.defineProperty(chatArea, 'scrollHeight', { value: 5000, configurable: true })
    Object.defineProperty(chatArea, 'clientHeight', { value: 800, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', { value: 0, writable: true, configurable: true })

    await panUp(chatArea, 2)
    const callsBefore = messagesCalls.length
    await panDown(chatArea, 2)
    await panDown(chatArea, 2)
    expect(messagesCalls.length).toBe(callsBefore)
    expect(document.querySelector('.older-loading')).toBeFalsy()
    expect(document.querySelector('[data-msg-id="50"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="46"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="45"]')).toBeNull()
  })

  it('v3.92 会话期间发送用户消息 → 自动刷新索引（对话页签），点位仍=窗口消息组数', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    await waitFor(() => expect(userMsgsTabText()).toBe('对话11'))
    const callsAfterMount = indexCalls
    extraTurns = [{ id: 51, snippet: '新发送的消息' }]
    act(() => {
      // 走真实发送链路：appendMessage 触发 5 轮窗口收敛
      appendMessage('conv-paging', { id: '51', role: 'user', content: '新发送的消息', ts: 999 })
    })
    // 窗口内出现索引未覆盖的新 user 消息 → 去重后自动补拉一次（对话页签变全量 12）
    await waitFor(() => expect(userMsgsTabText()).toBe('对话12'), { timeout: 3000 })
    expect(indexCalls).toBeGreaterThan(callsAfterMount)
    expect(dotCount()).toBe(5) // 点位仍=窗口组数（新轮到达后窗口仍 5 轮）
    // 索引已覆盖最新（tail=51）→ 不再重复拉取（目标 id 去重防循环）
    const callsSettled = indexCalls
    await new Promise((r) => setTimeout(r, 700))
    expect(indexCalls).toBe(callsSettled)
  })

  it('v3.92 索引拉取失败自动退避重试，不再静默卡在「只剩当前窗口」的回退态', async () => {
    indexFailFirst = 2
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    // 前 2 次失败 → 退避重试第 3 次成功 → 对话页签全量 11 出现
    await waitFor(() => expect(userMsgsTabText()).toBe('对话11'), { timeout: 4000 })
    expect(indexCalls).toBeGreaterThanOrEqual(3)
    expect(dotCount()).toBe(5)
  })

  it('v3.98 索引含归档/未加载轮次不增加点位（点位与窗口轮次 1:1，对话页签仍全量 111）', async () => {
    extraTurns = Array.from({ length: 100 }, (_, i) => ({ id: 100 + i, snippet: `归档轮次${i}` }))
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    await waitFor(() => expect(userMsgsTabText()).toBe('对话111'))
    // 点位不被索引放大：仍 = 窗口 5 组（5 轮）
    await waitFor(() => expect(dotCount()).toBe(5))
  })

  it('v3.99 一轮含多条消息（提问+多角色回复+工具卡）时点位仍=轮次（组）数：点位不按消息条数放大', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    await waitFor(() => expect(dotCount()).toBe(5))
    // 第 5 组（最新一轮）追加多条同轮消息：main 回复 + 工具卡 + 专家回复（无新 user 提问）
    act(() => {
      appendMessage('conv-paging', { id: '52', role: 'main', content: '正在处理…', ts: 1000 })
      appendMessage('conv-paging', { id: '53', role: 'system', content: '工具调用卡片', ts: 1001 })
      appendMessage('conv-paging', { id: '54', role: 'expert', content: '专家分析', ts: 1002 })
    })
    // 组数仍 5：同一轮内的多条消息不新增点位
    await waitFor(() => expect(groupCount()).toBe(5))
    expect(dotCount()).toBe(5)
    // 消息条数已超过 5（5 轮共 ≥8 条），点位仍=5（逐组计数，非逐消息）
    expect(document.querySelectorAll('[data-msg-id]').length).toBeGreaterThan(5)
  })

  it('v3.96 清空上下文后锚点一并清空：滚动条导航点与右侧「对话」页签不再残留', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    // 前置：5 个导航点，「对话」页签计数 11（与迷你地图不同源，页签仍全量）
    await waitFor(() => expect(dotCount()).toBe(5))
    expect(userMsgsTabText()).toBe('对话11')

    // 点击「刷新上下文」按钮 → 确认弹窗「清空」→ 触发 DELETE /context
    const indexCallsAtClear = indexCalls
    fireEvent.click(document.querySelector('.clear-ctx-btn') as HTMLElement)
    await waitFor(() => expect(document.querySelector('.dialog-danger')).toBeTruthy())
    fireEvent.click(document.querySelector('.dialog-danger') as HTMLElement)
    await waitFor(() => expect(contextClearCalls).toBe(1))

    // 滚动条导航点整体消失；「对话」页签计数消失（索引与消息窗口均已清空）
    await waitFor(() => expect(document.querySelector('.scroll-nav')).toBeNull())
    expect(userMsgsTabText()).toBe('对话')
    await waitFor(() => expect(groupCount()).toBe(0))
    // 清空后不重新拉索引（避免已删消息的旧锚点被重新写入）
    await new Promise((r) => setTimeout(r, 700))
    expect(document.querySelector('.scroll-nav')).toBeNull()
    expect(indexCalls).toBe(indexCallsAtClear)
  })

  it('v4.x 清空上下文后不再出现「加载更早消息」提示条：分页状态归零，新消息也不触发', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    await waitFor(() => expect(document.querySelector('.older-bar')).not.toBeNull())

    fireEvent.click(document.querySelector('.clear-ctx-btn') as HTMLElement)
    await waitFor(() => expect(document.querySelector('.dialog-danger')).toBeTruthy())
    fireEvent.click(document.querySelector('.dialog-danger') as HTMLElement)
    await waitFor(() => expect(contextClearCalls).toBe(1))
    await waitFor(() => expect(groupCount()).toBe(0))

    expect(document.querySelector('.older-bar')).toBeNull()
    expect(getConvHasMore('conv-paging')).toBe(false)

    act(() => {
      appendMessage('conv-paging', { id: '9001', role: 'user', content: '清空后的新提问', ts: 9000 })
    })
    await waitFor(() => expect(groupCount()).toBe(1))
    expect(document.querySelector('.older-bar')).toBeNull()
  })

  it('v4.x 清空上下文后，清空前发起的更早加载响应作废：不写回旧消息、不复活提示条', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    Object.defineProperty(chatArea, 'scrollHeight', { value: 5000, configurable: true })
    Object.defineProperty(chatArea, 'clientHeight', { value: 800, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', { value: 0, writable: true, configurable: true })
    await panUpUntil(chatArea, () => olderDeferred !== null, 16)
    expect(olderDeferred).not.toBeNull()

    fireEvent.click(document.querySelector('.clear-ctx-btn') as HTMLElement)
    await waitFor(() => expect(document.querySelector('.dialog-danger')).toBeTruthy())
    fireEvent.click(document.querySelector('.dialog-danger') as HTMLElement)
    await waitFor(() => expect(contextClearCalls).toBe(1))
    await waitFor(() => expect(groupCount()).toBe(0))

    await act(async () => {
      const pending = olderDeferred
      olderDeferred = null
      pending?.resolve(jsonResponse(pending.payload))
    })
    await new Promise((r) => setTimeout(r, 80))
    expect(groupCount()).toBe(0)
    expect(document.querySelector('.older-bar')).toBeNull()
  })

  it('v3.97 清空上下文后即时刷新协作状态：技能随清空结束，工作流面板数据源同步', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const collabCallsAtClear = collabStatusCalls
    // 点击「刷新上下文」→ 确认弹窗「清空」→ DELETE /context 成功
    fireEvent.click(document.querySelector('.clear-ctx-btn') as HTMLElement)
    await waitFor(() => expect(document.querySelector('.dialog-danger')).toBeTruthy())
    fireEvent.click(document.querySelector('.dialog-danger') as HTMLElement)
    await waitFor(() => expect(contextClearCalls).toBe(1))
    // 清空成功 → 前端立即重拉协作状态（后端已把激活技能实例置 aborted 终态）
    await waitFor(() => expect(collabStatusCalls).toBeGreaterThan(collabCallsAtClear))
  })

  it('上翻阅读中新轮次到达：窗口保留已上移的阅读位置，回到最新按钮仍可见', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    Object.defineProperty(chatArea, 'scrollHeight', { value: 5000, configurable: true })
    Object.defineProperty(chatArea, 'clientHeight', { value: 800, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', { value: 0, writable: true, configurable: true })
    await panUp(chatArea, 2)
    expect(document.querySelector('[data-msg-id="44"]')).not.toBeNull()

    act(() => {
      appendMessage('conv-paging', { id: '51', role: 'user', content: '新提问', ts: 9000 })
    })
    await tick(120)
    // 非跟随态：新轮到达不移动窗口，阅读位置保持
    expect(document.querySelector('[data-msg-id="44"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="48"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="51"]')).toBeNull()
    expect(document.querySelector('.scroll-bottom-btn')).toBeTruthy()
  })

  it('连续上翻逐轮前移：窗口恒为 5 轮不累积', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    Object.defineProperty(chatArea, 'scrollHeight', { value: 5000, configurable: true })
    Object.defineProperty(chatArea, 'clientHeight', { value: 800, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', { value: 0, writable: true, configurable: true })

    await panUp(chatArea)
    expect(document.querySelector('[data-msg-id="45"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="50"]')).toBeNull()
    expect(groupCount()).toBe(5)
    await panUp(chatArea)
    expect(document.querySelector('[data-msg-id="44"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="45"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="49"]')).toBeNull()
    expect(groupCount()).toBe(5)
    expect(dotCount()).toBe(5)
  })

  it('v4.0 贴底状态下跟随消息增长：单次增量超过 24px 阈值仍固定在底部', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    let height = 4000
    let top = 0
    Object.defineProperty(chatArea, 'clientHeight', { value: 800, configurable: true })
    Object.defineProperty(chatArea, 'scrollHeight', { get: () => height, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', {
      get: () => top,
      set: (v: number) => { top = v },
      configurable: true,
    })
    // 贴底（距底 0 < 24px 阈值）→ 回车发送：单次增长 200px（远超阈值）仍应贴底
    top = height - 800
    fireEvent.scroll(chatArea)
    height += 200
    act(() => {
      appendMessage('conv-paging', { id: '56', role: 'user', content: '回车发送的新消息', ts: 2000 })
    })
    await waitFor(() => expect(chatArea.scrollTop).toBe(height))
    // 流式输出分块到达：每次都从贴底起算的小增量增长 → 仍应贴底
    for (let i = 0; i < 3; i++) {
      top = height - 800
      fireEvent.scroll(chatArea)
      height += 60
      act(() => {
        appendMessage('conv-paging', { id: String(57 + i), role: 'main', content: `流式分块${i}`, ts: 2001 + i })
      })
      await waitFor(() => expect(chatArea.scrollTop).toBe(height))
    }
  })

  it('v4.0 划出阈值后不跟随：内容增长不改变阅读位置', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    let height = 4000
    let top = 0
    Object.defineProperty(chatArea, 'clientHeight', { value: 800, configurable: true })
    Object.defineProperty(chatArea, 'scrollHeight', { get: () => height, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', {
      get: () => top,
      set: (v: number) => { top = v },
      configurable: true,
    })
    // 距底 1200px（已划出 24px 阈值）→ 关闭跟随
    top = 2000
    fireEvent.scroll(chatArea)
    height += 300
    act(() => {
      appendMessage('conv-paging', { id: '56', role: 'user', content: '新消息到达', ts: 2000 })
    })
    await new Promise((r) => setTimeout(r, 60))
    expect(chatArea.scrollTop).toBe(2000)
  })

  it('v4.1 发送后输入框回落的布局夹紧不关闭底部跟随：回车发送贴底并继续跟随流式输出', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    let height = 1200
    let view = 700
    let top = 0
    Object.defineProperty(chatArea, 'scrollHeight', { get: () => height, configurable: true })
    Object.defineProperty(chatArea, 'clientHeight', { get: () => view, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', {
      get: () => top,
      set: (v: number) => { top = Math.max(0, Math.min(v, height - view)) },
      configurable: true,
    })
    top = height - view
    fireEvent.scroll(chatArea)
    const ta = screen.getByLabelText('消息输入') as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: '回车发送的消息' } })
    fireEvent.keyDown(ta, { key: 'Enter' })
    await waitFor(() => expect(chatArea.scrollTop).toBe(height - view))
    view = 800
    top = Math.min(top, height - view)
    fireEvent.scroll(chatArea)
    height += 240
    act(() => {
      appendMessage('conv-paging', { id: '57', role: 'main', content: '流式输出', ts: 3000 })
    })
    await waitFor(() => expect(chatArea.scrollTop).toBe(height - view))
  })

  it('v4.1 用户主动上滚（内容同时增长）仍关闭跟随：阅读位置不被弹走', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    let height = 5000
    let view = 800
    let top = 0
    Object.defineProperty(chatArea, 'scrollHeight', { get: () => height, configurable: true })
    Object.defineProperty(chatArea, 'clientHeight', { get: () => view, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', {
      get: () => top,
      set: (v: number) => { top = Math.max(0, Math.min(v, height - view)) },
      configurable: true,
    })
    top = height - view
    fireEvent.scroll(chatArea)
    top = 3700
    fireEvent.scroll(chatArea)
    height += 300
    act(() => {
      appendMessage('conv-paging', { id: '58', role: 'main', content: '新内容', ts: 4000 })
    })
    await new Promise((r) => setTimeout(r, 60))
    expect(chatArea.scrollTop).toBe(3700)
  })

  it('v4.1 上滚阅读中回车发送：回到最新侧并重新开启跟随', async () => {
    render(<App />)
    await waitFor(() => expect(groupCount()).toBe(5))
    const chatArea = document.querySelector('.chat-area') as HTMLElement
    let height = 3000
    let view = 800
    let top = 0
    Object.defineProperty(chatArea, 'scrollHeight', { get: () => height, configurable: true })
    Object.defineProperty(chatArea, 'clientHeight', { get: () => view, configurable: true })
    Object.defineProperty(chatArea, 'scrollTop', {
      get: () => top,
      set: (v: number) => { top = Math.max(0, Math.min(v, height - view)) },
      configurable: true,
    })
    top = height - view
    fireEvent.scroll(chatArea)
    top = 1000
    fireEvent.scroll(chatArea)
    expect(document.querySelector('.scroll-bottom-btn')).toBeTruthy()
    const ta = screen.getByLabelText('消息输入') as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: '读历史时发消息' } })
    fireEvent.keyDown(ta, { key: 'Enter' })
    await waitFor(() => expect(chatArea.scrollTop).toBe(height - view))
    expect(document.querySelector('.scroll-bottom-btn')).toBeFalsy()
    height += 200
    act(() => {
      appendMessage('conv-paging', { id: '59', role: 'main', content: '流式输出', ts: 5000 })
    })
    await waitFor(() => expect(chatArea.scrollTop).toBe(height - view))
  })
})

const convItem = (id: string, title: string) => ({
  id,
  title,
  expertise: [],
  skill: '',
  mode: '',
  permissionMode: '',
  costTotal: 0,
  tokensTotal: 0,
  updatedAt: '',
  projectId: '',
  createdAt: '',
  starred: false,
})

async function setupStaleWindow() {
  render(<App />)
  await waitFor(() => expect(groupCount()).toBe(5))
  const chatArea = document.querySelector('.chat-area') as HTMLElement
  Object.defineProperty(chatArea, 'scrollHeight', { value: 5000, configurable: true })
  Object.defineProperty(chatArea, 'clientHeight', { value: 800, configurable: true })
  Object.defineProperty(chatArea, 'scrollTop', { value: 0, writable: true, configurable: true })
  await panUp(chatArea, 3)
  expect(document.querySelector('[data-msg-id="43"]')).not.toBeNull()
  expect(document.querySelector('[data-msg-id="47"]')).not.toBeNull()
  expect(document.querySelector('[data-msg-id="50"]')).toBeNull()
  return chatArea
}

describe('历史窗口中发送与切回会话（回最新 + 贴底）', () => {
  beforeEach(() => {
    act(() => {
      clearConversationMessages('conv-b')
      sessionStore.set({
        conversations: [convItem('conv-paging', '主页'), convItem('conv-b', '会话B')],
        runningConvIds: [],
      })
    })
  })

  afterEach(() => {
    act(() => {
      for (const id of sessionStore.get().runningConvIds) setRunningConvId(id, false)
    })
  })

  it('上翻至旧窗口（最新轮不在展示区）后回车发送：窗口回最新、乐观消息保持在末尾并强制贴底', async () => {
    const chatArea = await setupStaleWindow()
    const ta = screen.getByLabelText('消息输入') as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: '读历史时发消息' } })
    fireEvent.keyDown(ta, { key: 'Enter' })
    await waitFor(() => expect(document.querySelector('[data-msg-id="50"]')).not.toBeNull())
    expect(document.querySelector('[data-msg-id="47"]')).not.toBeNull()
    expect(document.querySelector('[data-msg-id="46"]')).toBeNull()
    expect(document.querySelector('[data-msg-id="43"]')).toBeNull()
    const ids = Array.from(document.querySelectorAll('[data-msg-id]')).map((el) => el.getAttribute('data-msg-id'))
    const synthUser = ids.find((id) => (id ?? '').startsWith('u-'))
    expect(synthUser).toBeTruthy()
    expect(ids.indexOf(synthUser as string)).toBeGreaterThan(ids.indexOf('50'))
    await waitFor(() => expect(chatArea.scrollTop).toBe(5000))
    expect(document.querySelector('.scroll-bottom-btn')).toBeFalsy()
  })

  it('窗口过期时点「回到最新」：一次点击完成窗口刷新并贴底（不再发起会被替换作废的平滑滚动）', async () => {
    const chatArea = await setupStaleWindow()
    expect(document.querySelector('.scroll-bottom-btn')).toBeTruthy()
    const smoothOpts: unknown[] = []
    const origScrollTo = Element.prototype.scrollTo
    Element.prototype.scrollTo = function (this: Element, opts?: unknown) {
      smoothOpts.push(opts)
    } as unknown as typeof Element.prototype.scrollTo
    try {
      fireEvent.click(document.querySelector('.scroll-bottom-btn') as HTMLElement)
      await waitFor(() => expect(document.querySelector('[data-msg-id="50"]')).not.toBeNull())
      expect(document.querySelector('[data-msg-id="43"]')).toBeNull()
      await waitFor(() => expect(chatArea.scrollTop).toBe(5000))
      expect(document.querySelector('.scroll-bottom-btn')).toBeFalsy()
      // 平滑滚动的目标偏移会被窗口替换后的新高度作废（滚到中间那一页）→ 过期窗口路径改为刷新后瞬时贴底
      expect(smoothOpts).toEqual([])
    } finally {
      Element.prototype.scrollTo = origScrollTo
    }
  })

  it('切走再切回会话：回拉最新页收敛窗口并强制贴底（旧窗口轮次不再展示）', async () => {
    const chatArea = await setupStaleWindow()
    const rows = () => Array.from(document.querySelectorAll('.sb-conv'))
    const rowByTitle = (t: string) => rows().find((r) => r.querySelector('.sb-conv-title')?.textContent === t)
    const rowB = rowByTitle('会话B')
    expect(rowB).toBeTruthy()
    fireEvent.click(rowB as HTMLElement)
    await waitFor(() => expect(sessionStore.get().activeConvId).toBe('conv-b'))
    const rowMain = rowByTitle('主页')
    fireEvent.click(rowMain as HTMLElement)
    await waitFor(() => expect(sessionStore.get().activeConvId).toBe('conv-paging'))
    await waitFor(() => expect(document.querySelector('[data-msg-id="50"]')).not.toBeNull())
    expect(document.querySelector('[data-msg-id="43"]')).toBeNull()
    await waitFor(() => expect(chatArea.scrollTop).toBe(5000))
    expect(document.querySelector('.scroll-bottom-btn')).toBeFalsy()
  })

  it('切回运行中会话：停止按钮恢复（不再显示向上发送箭头）', async () => {
    await setupStaleWindow()
    act(() => {
      setRunningConvId('conv-paging', true)
    })
    const rows = () => Array.from(document.querySelectorAll('.sb-conv'))
    const rowByTitle = (t: string) => rows().find((r) => r.querySelector('.sb-conv-title')?.textContent === t)
    const rowB = rowByTitle('会话B')
    fireEvent.click(rowB as HTMLElement)
    await waitFor(() => expect(sessionStore.get().activeConvId).toBe('conv-b'))
    await waitFor(() => expect(screen.getByLabelText('发送消息')).toBeTruthy())
    const rowMain = rowByTitle('主页')
    fireEvent.click(rowMain as HTMLElement)
    await waitFor(() => expect(screen.getByLabelText('停止当前任务')).toBeTruthy())
  })
})
