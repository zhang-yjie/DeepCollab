const THINKING_TAG_RE = /<\s*\/?\s*thinking\s*>/i
const THINKING_OPEN_RE = /<\s*thinking\s*>/gi
const THINKING_CLOSE_RE = /<\s*\/\s*thinking\s*>/gi

export function stripThinkingBlocks(text: string): string {
  if (!text) return text
  const norm = text.replace(/\uff1c/g, '<').replace(/\uff1e/g, '>')
  if (!THINKING_TAG_RE.test(norm)) return text
  let out = ''
  let pos = 0
  while (pos < norm.length) {
    THINKING_OPEN_RE.lastIndex = pos
    const open = THINKING_OPEN_RE.exec(norm)
    if (!open) {
      out += norm.slice(pos)
      break
    }
    out += norm.slice(pos, open.index)
    THINKING_CLOSE_RE.lastIndex = open.index + open[0].length
    const close = THINKING_CLOSE_RE.exec(norm)
    if (!close) break
    pos = close.index + close[0].length
  }
  const visible = out.replace(THINKING_CLOSE_RE, '')
  if (visible === norm) return text
  return visible.replace(/\n{3,}/g, '\n\n').trim()
}
