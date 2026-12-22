                                                                    
                                                                           
                                                       
import { RoleBadge } from './RoleBadge'
import { ROLE_LABEL } from '../store/subtasks'
import { useRoleModels, useRoleNames } from '../store/session'
import { fmtDur } from '../lib/dur'
import type { ChatMessage } from '../store/messages'
import type { RoleKey } from '../types'

                                                
function formatTime(ts: number): string {
  const d = new Date(ts)
  const now = new Date()
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  const hhmm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  if (sameDay) return hhmm
  return `${d.getMonth() + 1}月${d.getDate()}日 ${hhmm}`
}

export function MessageHeader({ m }: { m: ChatMessage }) {
  const roleNames = useRoleNames()
  const roleModels = useRoleModels()
  const role = m.role as RoleKey // 渲染前提：role 非 user/system，必为 RoleKey
  const name = roleNames[role] ?? ROLE_LABEL[role]
  const model = roleModels[role]
  return (
    <div className="msg-header">
      <RoleBadge role={role} size={18} />
      <span className="msg-header-name">{name}</span>
      {m.turnDurationMs != null && (
        <span className="msg-header-dur" title="本轮总耗时（输入→结束）">
          {fmtDur(m.turnDurationMs / 1000)}
        </span>
      )}
      {model && <span className="msg-header-model">{model}</span>}
      <span className="msg-header-time">{formatTime(m.ts)}</span>
    </div>
  )
}
