                                                        
                                              
                                      
                                                
                                              
                                         
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useHasRunningSubtask, useSubtasks, type SubtaskItem } from '../store/subtasks'
import { useReviews } from '../store/reviews'
import { useTests } from '../store/tests'
import { toast } from '../store/dialog'
import type { ChatMessage, FlowSeg, ToolCallItem } from '../store/messages'
import { fmtDur } from '../lib/dur'
import { isMessageRendered, visibleSegs } from '../lib/msgActivity'
import { jumpToLiveThinking, revealThinkingSeg, useActiveThinkingSegIds } from '../store/session'
import { openLightbox } from '../store/lightbox'
import { useActivityLabel } from '../store/activity'
import { resolveImageSrc } from '../lib/imgSrc'
import { measureFold, sameFold, type FoldMeasure } from '../lib/messageFold'
import { MessageHeader } from './MessageHeader'
import { HistoryThinking, MsgContent, SysBadge } from './MsgContent'
import { SubtaskCard } from './SubtaskCard'
import { ReviewCard } from './ReviewCard'
import { TestResultRow } from './TestResultRow'

                                               
                                                
                              
                                                
                                                 
                                                           
                                           
                                                       
                                                

interface Props {
  m: ChatMessage
  merged?: boolean
  showCopy?: boolean
  isLastUser?: boolean
  copiedId: string | null
  onCopy: (id: string, text: string) => void
  onOpenDrawer: (st: SubtaskItem) => void
  onStopTool?: (toolCallId: string) => void
  onRetract?: (m: ChatMessage) => void
  onResend?: (m: ChatMessage) => void
}

                                                           
                                                            
function CardBody({ m, onOpenDrawer }: { m: ChatMessage; onOpenDrawer: (st: SubtaskItem) => void }) {
                                                  
  const subtasks = useSubtasks(m.convId)
  const reviews = useReviews()
  const tests = useTests()
  switch (m.card) {
    case 'subtask': {
      const st = subtasks.find((x) => x.taskId === m.cardId)
      if (!st) return <div className="card-fallback">{m.content}</div>
      return <SubtaskCard st={st} onOpen={onOpenDrawer} />
    }
    case 'review': {
      const rv = reviews.find((x) => x.target === m.cardId)
      if (!rv) return <div className="card-fallback">{m.content}</div>
      return <ReviewCard rv={rv} />
    }
    case 'test': {
      const row = tests.find((x) => x.name === m.cardId)
      if (!row) return <div className="card-fallback">{m.content}</div>
      return <TestResultRow row={row} />
    }
    default:
                                                   
      return <div className="card-fallback">{m.content}</div>
  }
}

                                                     
function CopyButton({ m, copiedId, onCopy, showCopy }: { m: ChatMessage; copiedId: string | null; onCopy: (id: string, text: string) => void; showCopy: boolean }) {
  if (!showCopy || m.streaming || !m.content) return null
  return (
    <button
      className={`msg-copy${copiedId === m.id ? ' copied' : ''}`}
      title={copiedId === m.id ? '已复制' : '复制内容'}
      aria-label="复制消息内容"
      onClick={() => onCopy(m.id, m.content)}
    >
      {copiedId === m.id ? (
        <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M2.5 8.5l3.5 3.5 7-8" />
        </svg>
      ) : (
        <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" aria-hidden="true">
          <rect x="5.5" y="5.5" width="9" height="9" rx="1.5" />
          <path d="M10.5 5.5v-2a1.5 1.5 0 0 0-1.5-1.5H4a1.5 1.5 0 0 0-1.5 1.5v5A1.5 1.5 0 0 0 4 10h1.5" />
        </svg>
      )}
    </button>
  )
}

function toolBusyText(t: ToolCallItem, now: number): string {
  return `工具调用中 · ${t.name} · ${fmtDur((now - t.ts) / 1000)}`
}

export function MessageItem({ m, merged, showCopy = true, isLastUser, copiedId, onCopy, onOpenDrawer, onStopTool, onRetract, onResend }: Props) {
                                         
                                    
  const activeSegIds = useActiveThinkingSegIds()
                                              
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!m.streaming) return
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [m.streaming, m.id])
                                         
                                                     
                                         
                                                      
                                                           
  const hasRunningSubtask = useHasRunningSubtask(m.convId)
  const liveTool = (m.tools ?? []).find((t) => t.status === 'running' && now - t.ts < TOOL_STALL_MS)
  const runningTool = (m.tools ?? []).find((t) => t.status === 'running')
  const stopToolId = runningTool && now - runningTool.ts >= TOOL_STOP_BTN_DELAY_MS ? runningTool.id : undefined
  const liveBusy = hasRunningSubtask
    ? '任务执行中'
    : liveTool
      ? toolBusyText(liveTool, now)
      : ''
  const busyWord = liveBusy || '等待中'
  const startWord = liveBusy || ((m.tools?.length ?? 0) > 0 ? '等待中' : '思考中')
  const startBusy = !!m.streaming && (!m.flow || m.flow.length === 0) && !m.content
  useActivityLabel(startBusy)
  const foldScoped = m.role !== 'user' && m.role !== 'system' && !m.card && !m.streaming
  const [fold, setFold] = useState<FoldMeasure | null>(null)
  const [foldProbed, setFoldProbed] = useState(false)
  const [foldOpen, setFoldOpen] = useState(false)
  const [foldAnim, setFoldAnim] = useState(false)
  const foldRootRef = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    const root = foldRootRef.current
    if (!root || !foldScoped) {
      setFold(null)
      setFoldProbed(false)
      setFoldOpen(false)
      return
    }
    const inner = root.firstElementChild as HTMLElement | null
    if (!inner) return
    const measure = () => {
      const next = measureFold(inner)
      setFold((prev) => (sameFold(prev, next) ? prev : next))
      setFoldProbed(true)
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(inner)
    return () => ro.disconnect()
  }, [foldScoped, m.id, m.content])

  useEffect(() => {
    if (!fold || foldAnim) return
    if (typeof requestAnimationFrame !== 'function') {
      setFoldAnim(true)
      return
    }
    const id = requestAnimationFrame(() => setFoldAnim(true))
    return () => cancelAnimationFrame(id)
  }, [fold, foldAnim])

  if (!isMessageRendered(m)) return null
  const isCard = !!m.card
  const isUser = m.role === 'user'
  const failedActions = !isCard && !!isLastUser && isUser && !!m.sendFailed
  const foldCollapsed = !!fold && !foldOpen
  const noSlice = foldScoped && (fold !== null || !foldProbed)
  return (
    <div className={`msg msg-${m.role}${isCard ? ' msg-card' : ''}${merged ? ' msg-merged' : ''}`} data-msg-id={m.id}>
      <div className="msg-body">
        {isCard ? (
          <CardBody m={m} onOpenDrawer={onOpenDrawer} />
        ) : (
          <>
            {                                          }
            {                                             }
            {!isUser && m.role !== 'system' && !merged && <MessageHeader m={m} />}
            <div className="msg-content-wrap">
              {m.role === 'system' && m.kind && <SysBadge kind={m.kind} />}
              {m.images && m.images.length > 0 && (
                <div className="msg-imgs">
                  {m.images.map((img, i) => (
                    (() => {
                      const src = resolveImageSrc(img)
                      return (
                        <img
                          key={i}
                          className="msg-img"
                          src={src}
                          alt=""
                          onClick={() => openLightbox(src)}
                        />
                      )
                    })()
                  ))}
                </div>
              )}
              {m.videos && m.videos.length > 0 && (
                <div className="msg-videos">
                  {m.videos.map((v, i) => (
                    <video
                      key={i}
                      className="msg-video"
                      src={resolveImageSrc(v)}
                      controls
                      preload="metadata"
                      playsInline
                    />
                  ))}
                </div>
              )}
              {isUser && m.attachments && m.attachments.length > 0 && (
                <div className="msg-attachments">
                  {m.attachments.map((a, i) => (
                    <button
                      key={i}
                      className="msg-attach"
                      onClick={async () => {
                        const err = await window.electronAPI?.openPath(a.path)
                        if (err) toast('文件已失效')
                      }}
                    >
                      {a.name}
                    </button>
                  ))}
                </div>
              )}
              {                                             
                                         
                                                   
                                                  }
              {fold ? (
                <button
                  className={`msg-fold-bar${foldOpen ? ' open' : ''}`}
                  aria-expanded={foldOpen}
                  onClick={() => setFoldOpen((v) => !v)}
                >
                  详细工作内容
                  {foldOpen ? (
                    <svg width="12" height="12" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true">
                      <path d="M917.994667 318.72a32 32 0 0 1 2.197333 42.816l-2.197333 2.432-362.026667 362.026667a32 32 0 0 1-47.466667-42.816l2.197334-2.432 362.026666-362.026667a32 32 0 0 1 45.269334 0z" />
                      <path d="M555.328 680.746667a32 32 0 0 1-42.816 47.445333l-2.432-2.197333-362.026667-362.026667a32 32 0 0 1 42.816-47.466667l2.432 2.197334 362.026667 362.026666z" />
                    </svg>
                  ) : (
                    <svg width="12" height="12" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true">
                      <path d="M291.7 73.174c-14.564 14.564-14.564 38.091 0 52.657l385.397 382.036-384.276 386.516c-14.564 14.564-14.564 38.092 0 52.657 14.564 14.564 38.091 14.564 52.657 0l407.803-411.164c1.12-1.12 1.12-1.12 1.12-2.241 6.722-6.722 11.203-16.805 11.203-25.768 0-10.083-3.361-19.046-11.203-26.888L344.357 73.176c-14.564-14.564-38.091-14.564-52.657 0v-0.002m0 0z" />
                    </svg>
                  )}
                </button>
              ) : null}
              <div
                className={`msg-fold-root${fold ? ' is-foldable' : ''}${fold && foldAnim ? ' is-animated' : ''}${foldCollapsed ? ' is-collapsed' : ''}`}
                ref={foldRootRef}
                style={fold ? { height: foldOpen ? fold.height : Math.max(0, fold.height - fold.offset) } : undefined}
              >
                <div
                  className="msg-fold-inner"
                  style={fold ? { transform: foldOpen ? 'translateY(0px)' : `translateY(-${fold.offset}px)` } : undefined}
                >
                  {!m.streaming && m.thinking && (!m.flow || m.flow.length === 0) ? (
                    <>
                      <HistoryThinking text={m.thinking} />
                      {m.content ? <MsgContent text={m.content} noCollapse={noSlice} /> : null}
                    </>
                  ) : m.flow && m.flow.length > 0 ? (
                    <>
                      <FlowSegments
                        flow={m.flow}
                        streaming={!!m.streaming}
                        activeSegIds={activeSegIds}
                        busyWord={busyWord}
                        stopToolId={stopToolId}
                        onStopTool={onStopTool}
                        noCollapse={noSlice}
                      />
                      {m.content && !m.flow.some((s) => s.kind === 'text' && s.text.trim() !== '') ? (
                        <MsgContent text={m.content} noCollapse={noSlice} />
                      ) : null}
                    </>
                  ) : (
                    <>
                      <MsgContent text={m.content} noCollapse={noSlice} />
                      {!!m.streaming && !!m.content && (
                        <TrailingWait lastText={m.content} streaming word={busyWord} stopToolId={stopToolId} onStopTool={onStopTool} />
                      )}
                    </>
                  )}
                </div>
              </div>
              {                                        
                                                  
                                                  
                                  
                                                   
                                                    }
              {startBusy && (
                <span className="msg-busy-row">
                  <button
                    className="msg-streaming"
                    title="跳到最新思考内容"
                    aria-label="跳到最新思考内容"
                    onClick={() => jumpToLiveThinking()}
                  >
                    <svg className="thinking-spinner" viewBox="0 0 16 16" aria-hidden="true">
                      <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeOpacity="0.25" strokeWidth="2" />
                      <path d="M14 8a6 6 0 0 0-6-6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                    </svg>
                    {startWord}…
                  </button>
                  {stopToolId && onStopTool ? <StopToolButton toolCallId={stopToolId} onStop={onStopTool} /> : null}
                </span>
              )}
            </div>
          </>
        )}
      </div>
      {                                               }
      {!isCard && (failedActions ? (
        <div className="msg-actions">
          <CopyButton m={m} copiedId={copiedId} onCopy={onCopy} showCopy={showCopy} />
          <button
            className="msg-act"
            title="删除这条发送失败的消息，内容放回输入框"
            aria-label="撤回这条消息"
            onClick={() => onRetract?.(m)}
          >
            <svg width="13" height="13" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true">
              <path d="M517.6 886.4c-11.2 0-22.4-4-32-11.2l-4.8-4c-84.8-70.4-284.8-236-367.2-306.4-16-13.6-24.8-32.8-24.8-52.8 0-19.2 8-37.6 23.2-51.2 88-75.2 326.4-273.6 374.4-312.8 12.8-11.2 32.8-13.6 48.8-7.2 16.8 7.2 27.2 22.4 27.2 41.6v171.2C644 368 903.2 440.8 936 776v2.4c0 16-9.6 28.8-24 32-14.4 4-29.6-2.4-36.8-13.6-84.8-125.6-245.6-130.4-312.8-126.4v173.6c0 16-8.8 29.6-24 37.6-6.4 3.2-13.6 4.8-20.8 4.8z m-4-49.6c0.8 0 0.8 0.8 0 0l0.8-181.6c0-16.8 12.8-30.4 28.8-31.2 55.2-5.6 225.6-11.2 337.6 104-52-267.2-270.4-318.4-339.2-328h-1.6c-15.2-3.2-25.6-15.2-25.6-30.4V187.2C461.6 230.4 229.6 424 142.4 497.6c-4.8 4.8-6.4 10.4-6.4 14.4 0 6.4 3.2 12 8 16 82.4 69.6 281.6 235.2 366.4 305.6l3.2 3.2z m0.8-653.6z" />
            </svg>
          </button>
          <button
            className="msg-act"
            title="删除这条消息并重新发送"
            aria-label="重发这条消息"
            onClick={() => onResend?.(m)}
          >
            <svg width="13" height="13" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true">
              <path d="M1013.761223 5.491925c-5.850936-5.299761-14.160961-6.889689-21.601826-4.21861L65.019208 340.118835c-31.862163 12.740625-54.417946 40.532572-60.31128 74.323848-5.893334 33.791276 5.914533 67.540154 32.095353 90.795506l238.022866 197.278304c-0.21199 1.038753-0.699568 2.013909-0.763166 3.09506l-14.584942 296.04465c-0.423981 8.734006 4.600193 16.959235 12.63463 20.520675 2.798274 1.208346 5.723742 1.823118 8.628011 1.823118 5.55415 0 11.002304-2.204701 15.030122-6.253718l128.296614-128.275415c8.310025-8.331224 8.310025-21.771418 0-30.060244-8.331224-8.331224-21.771418-8.331224-30.081443 0l-89.290373 89.269174 10.514726-212.66881 309.718033 256.699224C642.968745 1008.736683 666.033305 1017.555486 689.967025 1017.555486c42.80087 0 80.407974-27.304369 93.996561-69.236078L1020.120937 26.542576C1022.071249 18.889721 1019.61216 10.791686 1013.761223 5.491925zM302.384903 670.124353 64.510431 472.952045c-14.542544-12.910218-21.220243-32.031756-17.891993-51.174492 3.370648-19.142737 16.174871-34.914825 33.621684-41.91051l835.284732-305.266234L302.384903 670.124353zM743.113029 936.469142c-8.585613 26.647198-32.964513 38.539862-53.167202 38.539862-9.560769 0-23.679332-2.459089-37.352716-14.584942L335.349417 697.428722 959.703661 91.008869 743.113029 936.469142z" />
            </svg>
          </button>
        </div>
      ) : (
        <CopyButton m={m} copiedId={copiedId} onCopy={onCopy} showCopy={showCopy} />
      ))}
    </div>
  )
}

   
                                                      
                                             
                    
                                          
                                        
                                              
                                    
                              
                                          
                                            
                                     
   
function StopToolButton({ toolCallId, onStop }: { toolCallId: string; onStop: (id: string) => void }) {
  const [sentId, setSentId] = useState('')
  const sent = sentId === toolCallId
  return (
    <button
      className={`msg-tool-stop${sent ? ' sent' : ''}`}
      title="只中断这个工具调用，模型会换思路继续（不影响本轮对话）"
      disabled={sent}
      onClick={() => {
        setSentId(toolCallId)
        onStop(toolCallId)
      }}
    >
      {sent ? '已请求停止' : '停止'}
    </button>
  )
}

function ThinkingTag({ segs, streaming, activeSegIds, isLast, busyWord, stopToolId, onStopTool }: {
  segs: FlowSeg[]
  streaming: boolean
  activeSegIds: string[]
  isLast: boolean
  busyWord: string
  stopToolId?: string
  onStopTool?: (toolCallId: string) => void
}) {
  const open = segs.some((s) => !!s.segId && activeSegIds.includes(s.segId))
  const waiting = streaming && (segs.some((s) => !s.done) || isLast)
  useActivityLabel(waiting)
  const word = waiting ? (segs.some((s) => !s.done) ? '思考中' : busyWord) : ''
  if (waiting) {
    return (
      <span className="msg-busy-row">
        <button
          className="msg-thinking-tag thinking"
          title="跳到最新思考内容"
          aria-label="跳到最新思考内容"
          onClick={() => jumpToLiveThinking()}
        >
          <svg className="thinking-spinner" viewBox="0 0 16 16" aria-hidden="true">
            <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeOpacity="0.25" strokeWidth="2" />
            <path d="M14 8a6 6 0 0 0-6-6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          </svg>
          {word}…
        </button>
        {stopToolId && onStopTool ? <StopToolButton toolCallId={stopToolId} onStop={onStopTool} /> : null}
      </span>
    )
  }
  const ids = segs.map((s) => s.segId).filter((x): x is string => !!x)
  if (ids.length === 0) return null
  return (
    <button
      className={`msg-thinking-tag done${open ? ' active' : ''}`}
      title="展开协作面板「过程记录」对应思考过程"
      aria-label="查看思考过程"
      onClick={() => revealThinkingSeg(ids)}
    >
      思考过程
    </button>
  )
}

                                                     
const TRAILING_WAIT_MS = 1500

   
                                                      
                                                   
                                                               
                   
   
const TOOL_STOP_BTN_DELAY_MS = 20 * 1000
const TOOL_STALL_MS = 10 * 60 * 1000

   
                                                 
                                         
                                                              
                                             
                                                      
   
function TrailingWait({ lastText, streaming, word, stopToolId, onStopTool }: {
  lastText: string
  streaming: boolean
  word: string
  stopToolId?: string
  onStopTool?: (toolCallId: string) => void
}) {
  const [show, setShow] = useState(false)
  useActivityLabel(show)
  const prevTextRef = useRef(lastText)
  useEffect(() => {
    if (!streaming) {
      setShow(false)
      return
    }
    if (prevTextRef.current !== lastText) {
                             
      prevTextRef.current = lastText
      setShow(false)
    }
    const t = setTimeout(() => setShow(true), TRAILING_WAIT_MS)
    return () => clearTimeout(t)
  }, [lastText, streaming])
  if (!show) return null
  return (
    <span className="msg-busy-row">
      <button
        className="msg-thinking-tag thinking"
        title="跳到最新思考内容"
        aria-label="跳到最新思考内容"
        onClick={() => jumpToLiveThinking()}
      >
        <svg className="thinking-spinner" viewBox="0 0 16 16" aria-hidden="true">
          <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeOpacity="0.25" strokeWidth="2" />
          <path d="M14 8a6 6 0 0 0-6-6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
        </svg>
        {word}…
      </button>
      {stopToolId && onStopTool ? <StopToolButton toolCallId={stopToolId} onStop={onStopTool} /> : null}
    </span>
  )
}

   
                                          
                               
   
function FlowSegments({ flow, streaming, activeSegIds, busyWord, stopToolId, onStopTool, noCollapse }: {
  flow: FlowSeg[]
  streaming: boolean
  activeSegIds: string[]
  busyWord: string
  stopToolId?: string
  onStopTool?: (toolCallId: string) => void
  noCollapse?: boolean
}) {
  const out: React.ReactNode[] = []
  const segs = visibleSegs(flow)
  let group: FlowSeg[] = []
                                                      
                                            
  const flushGroup = (key: string, isLast: boolean) => {
    if (group.length === 0) return
    out.push(<ThinkingTag key={key} segs={group} streaming={streaming} activeSegIds={activeSegIds} isLast={isLast} busyWord={busyWord} stopToolId={stopToolId} onStopTool={onStopTool} />)
    group = []
  }
  segs.forEach((seg, i) => {
    if (seg.kind === 'thinking') {
      group.push(seg)
    } else {
      flushGroup(`t-${i}`, false)
      out.push(<MsgContent key={`x-${i}`} text={seg.text} noCollapse={noCollapse} />)
    }
  })
  flushGroup('t-end', true)
  // v3.55：末尾是正文段且消息仍流式 → 挂停顿检测标签（1.5s 无新 token 显示
  // 「等待中…」，覆盖「正文输出完停顿/等工具/下载」空窗——此前该间隙无任何
  // 提示，聊天区等待标签直接消失）。有未闭合思考段时 ThinkingTag 已显示
  // 「思考中…」，不重复挂。
  const lastSeg = segs[segs.length - 1]
  const openThinking = segs.some((s) => s.kind === 'thinking' && !s.done)
  if (streaming && !openThinking && lastSeg?.kind === 'text') {
    out.push(<TrailingWait key="trail-wait" lastText={lastSeg.text} streaming={streaming} word={busyWord} stopToolId={stopToolId} onStopTool={onStopTool} />)
  }
  return <>{out}</>
}
