import type { RoleKey } from '../types'

export const ALL_ROLES: RoleKey[] = ['main', 'expert', 'worker', 'subtask', 'inspector']

export const ROLE_LABEL: Record<RoleKey, string> = {
  main: '大哥',
  expert: '专家',
  worker: '牛马',
  subtask: '临时工',
  inspector: '评审员',
}

export const ROLE_COLOR: Record<RoleKey, string> = {
  main: '#f59e0b',
  expert: '#eab308',
  worker: '#22c55e',
  subtask: '#3b82f6',
  inspector: '#8b5cf6',
}

export const DEFAULT_ROLE_DOT_CHAR: Record<RoleKey, string> = {
  main: '大', expert: '专', worker: '牛', subtask: '临', inspector: '评',
}

export const DEFAULT_ROLE_NAMES: Record<string, string> = { ...ROLE_LABEL }

export const DEFAULT_ROLE_DOTS: Record<string, string> = { ...DEFAULT_ROLE_DOT_CHAR }

export const AT_ROLE_LABEL_TO_KEY: Record<string, RoleKey> = ALL_ROLES.reduce(
  (acc, k) => ({ ...acc, [ROLE_LABEL[k]]: k }),
  {} as Record<string, RoleKey>,
)

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

export function roleNameMap(customNames?: Record<string, string>): Record<string, RoleKey> {
  const map: Record<string, RoleKey> = { ...AT_ROLE_LABEL_TO_KEY }
  for (const [key, name] of Object.entries(customNames ?? {})) {
    const n = (name ?? '').trim()
    if (!n || n in map) continue
    map[n] = key as RoleKey
  }
  return map
}

export function resolveAtRole(
  text: string,
  customNames?: Record<string, string>,
): { role: RoleKey | null; rest: string } {
  const nameToKey = roleNameMap(customNames)
  const alts = [...new Set([...Object.keys(nameToKey), ...ALL_ROLES])].sort((a, b) => b.length - a.length)
  const m = new RegExp('^@(' + alts.map(escapeRegExp).join('|') + ')').exec(text)
  if (!m) return { role: null, rest: text }
  const raw = m[1]
  const role = nameToKey[raw] ?? (raw as RoleKey)
  const rest = text.slice(m[0].length).replace(/^[\s，,：:、;；。.!！?？]+/, '') || '开始执行'
  return { role, rest }
}
