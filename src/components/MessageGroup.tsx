                                                    
                                                                
                                                    
import type { MessageGroup as Group } from '../lib/groupMessages'
import type { SubtaskItem } from '../store/subtasks'
import { MessageItem } from './MessageItem'

interface Props {
  group: Group
                                           
  groupIndex?: number
  copiedId: string | null
  onCopy: (id: string, text: string) => void
  onOpenDrawer: (st: SubtaskItem) => void
  onStopTool?: (toolCallId: string) => void
}

export function MessageGroup({ group, groupIndex, copiedId, onCopy, onOpenDrawer, onStopTool }: Props) {
  let lastCopyIdx = -1
  group.messages.forEach((m, i) => {
    if (!m.card) lastCopyIdx = i
  })
  return (
    <div className="msg-group" data-msg-group={groupIndex} data-group-id={group.id}>
      <div className="msg-group-head">
        <span className="msg-group-num" hidden>#{group.turnIndex}</span>
      </div>
      {group.messages.map((m, i) => {
        const prev = i > 0 ? group.messages[i - 1] : undefined
        const sameRole = !!prev && prev.role === m.role && m.role !== 'user' && m.role !== 'system'
        const merged = sameRole && !m.card && !prev?.card
        const showCopy = m.role === 'user' || i === lastCopyIdx
        return (
          <MessageItem
            key={m.clientId ?? m.id}
            m={m}
            merged={merged}
            showCopy={showCopy}
            copiedId={copiedId}
            onCopy={onCopy}
            onOpenDrawer={onOpenDrawer}
            onStopTool={onStopTool}
          />
        )
      })}
    </div>
  )
}
