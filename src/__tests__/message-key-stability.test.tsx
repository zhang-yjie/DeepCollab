// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render } from '@testing-library/react'
import { MessageGroup } from '../components/MessageGroup'
import { groupMessages } from '../lib/groupMessages'
import type { ChatMessage } from '../store/messages'

const msg = (id: string, extra: Partial<ChatMessage> = {}): ChatMessage => ({
  id,
  convId: 'c1',
  role: 'main',
  content: '回复正文',
  ts: 1,
  ...extra,
})

const view = (messages: ChatMessage[]) => (
  <MessageGroup
    group={groupMessages(messages)[0]}
    groupIndex={0}
    copiedId={null}
    onCopy={() => {}}
    onOpenDrawer={() => {}}
  />
)

describe('消息渲染 key 稳定性', () => {
  afterEach(() => cleanup())

  it('clientId 不变、id 由本地占位换成数据库 id 时 DOM 节点被复用而非重建', () => {
    const { container, rerender } = render(view([msg('m-1', { clientId: 'm-1', streaming: true })]))
    const before = container.querySelector('[data-msg-id]') as HTMLElement
    expect(before.getAttribute('data-msg-id')).toBe('m-1')

    rerender(view([msg('12', { clientId: 'm-1' })]))
    const after = container.querySelector('[data-msg-id]') as HTMLElement
    expect(after.getAttribute('data-msg-id')).toBe('12')
    expect(after).toBe(before)
  })
})
