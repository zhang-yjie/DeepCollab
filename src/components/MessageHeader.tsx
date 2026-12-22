                                                                    
                                                                           
                                                       
import { RoleBadge } from './RoleBadge'
import { ROLE_LABEL } from '../store/subtasks'
import { useRoleModels, useRoleNames } from '../store/session'
import { fmtDur } from '../lib/dur'
import type { ChatMessage } from '../store/messages'
import type { RoleKey } from '../types'

                                                
function formatTime(ts: number): string {
  if (!Number.isFinite(ts) || ts <= 0) return ''
  const d = new Date(ts)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function MessageHeader({ m }: { m: ChatMessage }) {
  const roleNames = useRoleNames()
  const roleModels = useRoleModels()
  const role = m.role as RoleKey // 渲染前提：role 非 user/system，必为 RoleKey
  const name = roleNames[role] ?? ROLE_LABEL[role]
  const model = roleModels[role]
  const timeText = formatTime(m.ts)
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
      {timeText && <span className="msg-header-time" title={`消息时间 ${timeText}`}>{timeText}</span>}
    </div>
  )
}
