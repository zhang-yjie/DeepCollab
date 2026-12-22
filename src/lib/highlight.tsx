export function highlightMatches(text: string, terms: string[], hitClass = 'hl-hit') {
  if (terms.length === 0) return text
  const escaped = terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const re = new RegExp(`(${escaped.join('|')})`, 'gi')
  return text
    .split(re)
    .map((part, i) => (i % 2 === 1 ? <mark key={i} className={hitClass}>{part}</mark> : part))
}
