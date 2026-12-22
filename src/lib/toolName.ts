export const TOOL_NAME_PREFIX = 'dc__'

export function stripToolPrefix(name: string): string {
  if (!name || !name.startsWith(TOOL_NAME_PREFIX)) return name
  return name.slice(TOOL_NAME_PREFIX.length)
}
