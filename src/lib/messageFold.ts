export interface FoldMeasure {
  offset: number
  height: number
}

const FOLD_MIN_ABOVE = 160
const FOLD_MIN_TOTAL = 480
const FOLD_MIN_BELOW = 120

function isWholeBoldParagraph(p: HTMLElement): boolean {
  const kids = Array.from(p.childNodes).filter(
    (n) => n.nodeType !== Node.TEXT_NODE || (n.textContent ?? '').trim() !== '',
  )
  if (kids.length !== 1) return false
  const only = kids[0]
  return only.nodeType === Node.ELEMENT_NODE && (only as HTMLElement).tagName === 'STRONG'
}

export function findBoldAnchor(root: ParentNode): HTMLElement | null {
  const nodes = root.querySelectorAll<HTMLElement>('h1, h2, h3, h4, h5, h6, p')
  for (const el of Array.from(nodes)) {
    if (el.tagName !== 'P' || isWholeBoldParagraph(el)) return el
  }
  return null
}

export function measureFold(inner: HTMLElement): FoldMeasure | null {
  const anchor = findBoldAnchor(inner)
  if (!anchor) return null
  const box = inner.getBoundingClientRect()
  const offset = anchor.getBoundingClientRect().top - box.top
  if (box.height < FOLD_MIN_TOTAL) return null
  if (offset < FOLD_MIN_ABOVE) return null
  if (box.height - offset < FOLD_MIN_BELOW) return null
  return { offset, height: box.height }
}

export function sameFold(a: FoldMeasure | null, b: FoldMeasure | null): boolean {
  if (a === b) return true
  if (!a || !b) return false
  return Math.abs(a.offset - b.offset) < 1 && Math.abs(a.height - b.height) < 1
}
