import { useEffect } from 'react'
import { closeLightbox, useLightbox } from '../store/lightbox'

export function Lightbox() {
  const src = useLightbox()
  useEffect(() => {
    if (!src) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') closeLightbox()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [src])
  if (!src) return null
  return (
    <div className="lightbox-backdrop" role="dialog" aria-modal="true" aria-label="图片预览" onClick={closeLightbox}>
      <img className="lightbox-img" src={src} alt="" onClick={(e) => e.stopPropagation()} />
      <button className="lightbox-close" title="关闭预览" aria-label="关闭图片预览" onClick={closeLightbox}>
        <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
          <path d="M1 1l12 12M13 1L1 13" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
        </svg>
      </button>
    </div>
  )
}
