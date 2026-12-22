import { describe, expect, it } from 'vitest'
import {
  messagesStore,
  restoreConversationMessages,
  restoreLatestWindow,
  type ChatMessage,
} from './messages'

const conv = 'c-stream-order'
const UTEXT = '那么我们是不是可以认为存在回显重复的可能'
const ATEXT = '先正面回答'

const rows = () => [
  { id: '5416', role: 'user', content: UTEXT, ts: 1000 },
  {
    id: '5417',
    role: 'assistant',
    msg_type: 'normal',
    speaker: 'main',
    content: ATEXT,
    reasoning_content: '思'.repeat(30),
    ts: 2000,
  },
]

const userRow = (): ChatMessage => ({ id: '5416', convId: conv, role: 'user', content: UTEXT, ts: 1000 })

const liveRow = (): ChatMessage => ({
  id: 'm-live',
  convId: conv,
  role: 'main',
  content: '',
  streaming: true,
  ts: 1500,
  flow: [{ kind: 'thinking', text: '', done: true, ts: 1500 }],
})

const order = () => messagesStore.get().byConv[conv].map((m) => `${m.id}${m.streaming ? '*' : ''}`)

describe('流式占位排序（切回会话后不得插到该轮后端助手行之前）', () => {
  it('restoreConversationMessages：占位排在后端助手行之后', () => {
    messagesStore.set({ byConv: { [conv]: [userRow(), liveRow()] } })
    restoreConversationMessages(conv, rows())
    expect(order()).toEqual(['5416', '5417', 'm-live*'])
  })

  it('restoreLatestWindow：切回会话同序', () => {
    messagesStore.set({ byConv: { [conv]: [userRow(), liveRow()] } })
    restoreLatestWindow(conv, rows())
    expect(order()).toEqual(['5416', '5417', 'm-live*'])
  })

  it('非流式合成行仍锚定在其前驱数字行之后，不被挤到窗口末尾', () => {
    const optimistic: ChatMessage = {
      id: 'u-9',
      convId: conv,
      role: 'user',
      content: '还没落库的新提问',
      ts: 1600,
      optimistic: true,
    }
    messagesStore.set({ byConv: { [conv]: [userRow(), optimistic] } })
    restoreConversationMessages(conv, rows())
    expect(order()).toEqual(['5416', 'u-9', '5417'])
  })
})
