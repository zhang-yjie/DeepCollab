import { useEffect, useRef } from 'react'
import {
  beginSideChatTurn,
  failSideChatTurn,
  resetSideChatContext,
  setSideChatInput,
  setSideChatTools,
  stopSideChatTurn,
  useSideChat,
} from '../store/sidechat'
import { send as wsSend } from '../hooks/ws-manager'
import { MarkdownBody } from './MsgContent'

export function SideChatPanel({ convId }: { convId: string }) {
  const state = useSideChat()
  const listRef = useRef<HTMLDivElement>(null)
  const stickRef = useRef(true)
  const thinkRefs = useRef<Record<string, HTMLDivElement | null>>({})
  const thinkStick = useRef<Record<string, boolean>>({})

  useEffect(() => {
    const el = listRef.current
    if (!el || !stickRef.current) return
    el.scrollTop = el.scrollHeight
  }, [state.turns])

  useEffect(() => {
    for (const t of state.turns) {
      const el = thinkRefs.current[t.id]
      if (!el || thinkStick.current[t.id] === false) continue
      el.scrollTop = el.scrollHeight
    }
  }, [state.turns])

  const submit = () => {
    const question = state.input.trim()
    if (!question || state.busy) return
    const { reqId, messages } = beginSideChatTurn(convId, question)
    const ok = wsSend({
      type: 'side_chat',
      conversation_id: convId,
      req_id: reqId,
      messages,
      tools: state.tools,
    })
    if (!ok) failSideChatTurn(reqId, '连接未就绪，请稍后重试')
  }

  const stop = () => {
    const running = [...state.turns].reverse().find((t) => t.status === 'running')
    if (!running) return
    stopSideChatTurn(running.id)
    wsSend({ type: 'side_chat_stop', conversation_id: convId, req_id: running.id })
  }

  return (
    <div className="fp-side" data-testid="side-chat-panel">
      <div className="d-dim side-chat-hint">
        <label className="side-chat-tools" htmlFor="side-chat-tools-toggle">
          <input
            id="side-chat-tools-toggle"
            type="checkbox"
            checked={state.tools}
            onChange={(e) => setSideChatTools(e.target.checked)}
          />
          工具
        </label>
      </div>
      <div
        className="side-chat-turns"
        ref={listRef}
        onScroll={(e) => {
          const el = e.currentTarget
          stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60
        }}
      >
        {state.turns.length === 0 && <p className="d-dim">请问有什么可以帮您</p>}
        {state.turns.map((t) => (
          <div key={t.id} className="side-chat-turn">
            <div className="side-chat-q">{t.question}</div>
            {(t.reasoning || t.status === 'running') && (
              <>
                <div className="side-chat-think-label">思考</div>
                <div
                  className="side-chat-think"
                  ref={(el) => {
                    thinkRefs.current[t.id] = el
                  }}
                  onScroll={(e) => {
                    const el = e.currentTarget
                    thinkStick.current[t.id] =
                      el.scrollHeight - el.scrollTop - el.clientHeight < 40
                  }}
                >
                  {t.reasoning || '（等待模型输出…）'}
                </div>
              </>
            )}
            {t.status === 'error' && <div className="side-chat-err">{t.error}</div>}
            {t.status !== 'error' && (
              <div className="side-chat-a msg-content">
                {t.answer ? <MarkdownBody text={t.answer} /> : t.status === 'running' ? '思考中…' : ''}
              </div>
            )}
            {t.status === 'done' && (
              <div className="side-chat-acts">
                <span className="d-dim">
                  {t.model}
                  {t.elapsedMs ? ` · ${(t.elapsedMs / 1000).toFixed(1)}s` : ''}
                  {t.anchorMsgId ? ` · 基于截止 #${t.anchorMsgId}` : ''}
                </span>
              </div>
            )}
            {t.status === 'stopped' && (
              <div className="side-chat-acts">
                <span className="d-dim">已停止</span>
              </div>
            )}
          </div>
        ))}
      </div>
      <div className="side-chat-input">
        <div className="ia-shell side-chat-shell">
          <textarea
            rows={2}
            value={state.input}
            placeholder="问点什么…（Enter 发送，Shift+Enter 换行）"
            onChange={(e) => setSideChatInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault()
                submit()
              }
            }}
          />
          <div className="ia-toolbar">
            <div className="iat-right">
              <button
                className="clear-ctx-btn"
                onClick={resetSideChatContext}
                disabled={state.busy || state.turns.length === 0}
                title="重置上下文（丢弃本窗口问答，下一次咨询只带主对话当前上下文，不影响主会话）"
                aria-label="重置上下文"
              >
                <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9M13.5 1.5v3h-3" />
                </svg>
              </button>
              <button
                className={`send-btn${state.busy ? ' send-stop' : ''}`}
                onClick={state.busy ? stop : submit}
                disabled={!state.busy && !state.input.trim()}
                title={state.busy ? '停止当前咨询' : '发送消息'}
                aria-label={state.busy ? '停止当前咨询' : '发送消息'}
              >
                {state.busy ? (
                  <svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true">
                    <rect x="1" y="1" width="10" height="10" rx="2" fill="currentColor" />
                  </svg>
                ) : (
                  <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M8 13V3M3 8l5-5 5 5" />
                  </svg>
                )}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
