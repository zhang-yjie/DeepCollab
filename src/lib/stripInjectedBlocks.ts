export interface InjectedBlockSpec {
  key: string
  xmlTag?: string
  linePattern?: string
}

export const INJECTED_BLOCK_SPECS: readonly InjectedBlockSpec[] = [
  { key: 'time', xmlTag: 'sys_msg' },
  { key: 'collab-speaker', linePattern: '【协作角色「[^」\\n]{1,40}」发言[^】]{0,24}】[ \\t]*\\n?' },
  { key: 'history-addressee', linePattern: '【历史消息：用户当时对「[^」\\n]{1,40}」说[^】]{0,48}】[ \\t]*\\n?' },
]

const XML_TAGS: string[] = INJECTED_BLOCK_SPECS.filter((s) => s.xmlTag).map((s) => String(s.xmlTag))
const LINE_PATTERNS: string[] = INJECTED_BLOCK_SPECS.filter((s) => s.linePattern).map((s) => String(s.linePattern))
const TAG_ALT = XML_TAGS.join('|')

const CLOSED_BLOCK_RE = new RegExp(`<(${TAG_ALT})>[\\s\\S]*?</\\1>[ \\t]*\\n?`, 'gi')
const OPEN_BLOCK_RE = new RegExp(`<(${TAG_ALT})>[\\s\\S]*$`, 'i')
const LINE_MARK_RE = new RegExp(LINE_PATTERNS.join('|'), 'gm')
const FENCED_RE = /(```[\s\S]*?```|`[^`\n]*`)/g

function stripSegment(seg: string): string {
  return seg.replace(CLOSED_BLOCK_RE, '').replace(LINE_MARK_RE, '').replace(OPEN_BLOCK_RE, '')
}

export function stripInjectedBlocks(text: string): string {
  if (!text) return text
  const parts = text.split(FENCED_RE)
  let out = ''
  for (let i = 0; i < parts.length; i += 1) {
    out += i % 2 === 1 ? parts[i] : stripSegment(parts[i])
  }
  return out
}
