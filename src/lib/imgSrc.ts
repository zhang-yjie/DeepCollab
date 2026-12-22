import { API_BASE } from '../api'

export function resolveImageSrc(raw: unknown): string {
  const src = String(raw ?? '').trim()
  if (!src) return ''
  if (src.startsWith('data:') || /^[a-z][a-z0-9+.-]*:\/\//i.test(src)) return src
  const rel = src.replace(/^\/+/, '')
  if (rel.startsWith('api/')) return `${API_BASE}/${rel}`
  return `${API_BASE}/api/${rel}`
}
