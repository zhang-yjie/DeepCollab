                                                                                      
                                                                       
import { useState } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { resolveImageSrc } from '../lib/imgSrc'
import { openLightbox } from '../store/lightbox'
import { sanitizeToolLeak } from '../lib/sanitizeToolLeak'
import { stripThinkingBlocks } from '../lib/sanitizeThinking'
import { stripInjectedBlocks } from '../lib/stripInjectedBlocks'

const MSG_COLLAPSE_CHARS = 5000
const VIDEO_SRC_RE = /\.(mp4|webm|mov)(?:[?#].*)?$/i
const EXTERNAL_LINK_RE = /^(https?|mailto):/i

function openInSystemBrowser(href: string) {
  const api = (window as unknown as { electronAPI?: { openExternal?: (url: string) => Promise<unknown> } })
    .electronAPI
  if (!api?.openExternal) return false
  void api.openExternal(href)
  return true
}

const MD_COMPONENTS: Components = {
  a({ href, children, title }) {
    return (
      <a
        href={href}
        title={title}
        target="_blank"
        rel="noreferrer noopener"
        onClick={(e) => {
          if (!href || !EXTERNAL_LINK_RE.test(href)) return
          if (openInSystemBrowser(href)) e.preventDefault()
        }}
      >
        {children}
      </a>
    )
  },
  img({ src, alt }) {
    const real = resolveImageSrc(src)
    if (!real) return null
    if (VIDEO_SRC_RE.test(real)) {
      return <video className="msg-video" src={real} controls preload="metadata" playsInline />
    }
    return (
      <img
        className="msg-md-img"
        src={real}
        alt={alt ?? ''}
        loading="lazy"
        onClick={() => openLightbox(real)}
      />
    )
  },
}

export function cleanMsgText(text: string) {
  return stripInjectedBlocks(sanitizeToolLeak(stripThinkingBlocks(text)))
}

export function MarkdownBody({ text }: { text: string }) {
  return (
    <ReactMarkdown remarkPlugins={[remarkGfm]} components={MD_COMPONENTS}>
      {cleanMsgText(text)}
    </ReactMarkdown>
  )
}

export function MsgContent({ text, noCollapse }: { text: string; noCollapse?: boolean }) {
  const [expanded, setExpanded] = useState(false)
  // v3.73：渲染层工具调用 XML 泄漏兜底（主/子会话任何来源的脏标签都不展示）
  const safeText = cleanMsgText(text)
  const tooLong = !noCollapse && safeText.length > MSG_COLLAPSE_CHARS
  const collapsed = tooLong && !expanded
  return (
    <div className="msg-content">
      <MarkdownBody text={collapsed ? `${safeText.slice(0, MSG_COLLAPSE_CHARS)}…` : safeText} />
      {tooLong && (
        <button className="msg-expand" onClick={() => setExpanded(!expanded)}>
          {expanded ? '收起' : '展开全文'}
        </button>
      )}
    </div>
  )
}

export function HistoryThinking({ text }: { text: string }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="msg-history-thinking">
      <button
        className={`msg-thinking-tag done${open ? ' active' : ''}`}
        title="展开本次回复的历史思考过程"
        aria-label="查看历史思考过程"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        思考过程
      </button>
      {open && (
        <div className="msg-history-thinking-body">
          <ReactMarkdown remarkPlugins={[remarkGfm]} components={MD_COMPONENTS}>{text}</ReactMarkdown>
        </div>
      )}
    </div>
  )
}

                                                            
                                           
                                         
const SYS_KIND_META: Record<string, { label: string; cls: string }> = {
  error: { label: '错误', cls: 'sys-error' },
  busy: { label: '提示', cls: 'sys-busy' },
  explore: { label: '探索不可用', cls: 'sys-explore' },
  tlist: { label: '测试清单', cls: 'sys-tlist' },
  fold: { label: '折叠上下文', cls: 'sys-fold' },
  advice: { label: '建议', cls: 'sys-advice' },
  cost: { label: '预算', cls: 'sys-cost' },
}

export function SysBadge({ kind }: { kind: string }) {
  const meta = SYS_KIND_META[kind]
  if (!meta) return null                                    
  return <span className={`sys-badge ${meta.cls}`}>{meta.label}</span>
}
