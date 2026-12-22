import type { ChatMessage, FlowSeg } from '../store/messages'

export function visibleSegs(flow: FlowSeg[] | undefined): FlowSeg[] {
  return (flow ?? []).filter((s) => s.kind !== 'text' || s.text.trim() !== '')
}

export function isMessageRendered(m: ChatMessage): boolean {
  return m.card !== 'subtask'
}

export function lastRenderedMessage(list: ChatMessage[]): ChatMessage | undefined {
  for (let i = list.length - 1; i >= 0; i--) {
    if (isMessageRendered(list[i])) return list[i]
  }
  return undefined
}
