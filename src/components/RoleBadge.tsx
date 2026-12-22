                                                  
import { ROLE_COLOR, ROLE_LABEL } from '../store/subtasks'
import { useRoleDots, useRoleNames } from '../store/session'
import { DEFAULT_ROLE_DOT_CHAR } from '../lib/roles'
import type { RoleKey } from '../types'

export function RoleBadge({ role, size = 26 }: { role: RoleKey; size?: number }) {
  const roleNames = useRoleNames()
  const roleDots = useRoleDots()
  const label = roleNames[role] ?? ROLE_LABEL[role]
  const dot = roleDots[role] || DEFAULT_ROLE_DOT_CHAR[role] || '?'
  return (
    <span
      className="role-badge"
      style={{ background: ROLE_COLOR[role], width: size, height: size, fontSize: size * 0.46 }}
      title={label}
      aria-label={label}
    >
      {dot}
    </span>
  )
}
