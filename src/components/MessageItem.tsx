                                                        
                                              
                                      
                                                
                                              
                                         
import { useEffect, useRef, useState } from 'react'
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
  const base = `工具调用中 · ${t.name} · ${fmtDur((now - t.ts) / 1000)}`
  const p = t.progress
  if (!p) return base
  const last = fmtDur(p.lastOutputAgoS)
  if (p.warn) {
    const kind = p.warn === 'idle' ? '无输出' : '进展缓慢'
    return `${base} · 疑似卡住：${kind} ${last}`
  }
  return `${base} · 最近输出 ${last} 前${p.lines > 0 ? ` · ${p.lines} 行` : ''}`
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
  if (!isMessageRendered(m)) return null
  const isCard = !!m.card
  const isUser = m.role === 'user'
  const failedActions = !isCard && !!isLastUser && isUser && !!m.sendFailed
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
              {!m.streaming && m.thinking && (!m.flow || m.flow.length === 0) ? (
                <>
                  <HistoryThinking text={m.thinking} />
                  {m.content ? <MsgContent text={m.content} /> : null}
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
                  />
                  {m.content && !m.flow.some((s) => s.kind === 'text' && s.text.trim() !== '') ? (
                    <MsgContent text={m.content} />
                  ) : null}
                </>
              ) : (
                <>
                  <MsgContent text={m.content} />
                  {!!m.streaming && !!m.content && (
                    <TrailingWait lastText={m.content} streaming word={busyWord} stopToolId={stopToolId} onStopTool={onStopTool} />
                  )}
                </>
              )}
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
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M6 3.5L2.5 7L6 10.5" />
              <path d="M2.5 7h7.5a3.5 3.5 0 0 1 0 7h-2" />
            </svg>
          </button>
          <button
            className="msg-act"
            title="删除这条消息并重新发送"
            aria-label="重发这条消息"
            onClick={() => onResend?.(m)}
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8" />
              <path d="M21 3v5h-5" />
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

   
                                          
                               
   
function FlowSegments({ flow, streaming, activeSegIds, busyWord, stopToolId, onStopTool }: {
  flow: FlowSeg[]
  streaming: boolean
  activeSegIds: string[]
  busyWord: string
  stopToolId?: string
  onStopTool?: (toolCallId: string) => void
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
      out.push(<MsgContent key={`x-${i}`} text={seg.text} />)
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
