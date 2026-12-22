                                                  
import { ROLE_COLOR, ROLE_LABEL } from '../store/subtasks'
import { useRoleNames } from '../store/session'
import type { RoleKey } from '../types'

export function RoleBadge({ role, size = 26 }: { role: RoleKey; size?: number }) {
  const roleNames = useRoleNames()
  const label = roleNames[role] ?? ROLE_LABEL[role]
  return (
    <span
      className="role-badge"
      style={{ background: ROLE_COLOR[role], width: size, height: size, fontSize: size * 0.46 }}
      title={label}
      aria-label={label}
    >
      {role === 'main' ? '大' : role === 'expert' ? '专' : role === 'worker' ? '牛' : role === 'inspector' ? '评' : '工'}
    </span>
  )
}
