                                                    
                                                                
                                                    
import type { MessageGroup as Group } from '../lib/groupMessages'
import type { SubtaskItem } from '../store/subtasks'
import { MessageItem } from './MessageItem'

interface Props {
  group: Group
                                           
  groupIndex?: number
  copiedId: string | null
  onCopy: (id: string, text: string) => void
  onOpenDrawer: (st: SubtaskItem) => void
}

export function MessageGroup({ group, groupIndex, copiedId, onCopy, onOpenDrawer }: Props) {
  return (
    <div className="msg-group" data-msg-group={groupIndex}>
      <div className="msg-group-head">
        <span className="msg-group-num">#{group.turnIndex}</span>
      </div>
      {group.messages.map((m) => (
        <MessageItem
          key={m.id}
          m={m}
          copiedId={copiedId}
          onCopy={onCopy}
          onOpenDrawer={onOpenDrawer}
        />
      ))}
    </div>
  )
}
