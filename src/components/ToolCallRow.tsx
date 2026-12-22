                                                     
                                
                                    
                    
                            
import { useState } from 'react'
import type { ToolCallItem } from '../store/messages'
import { fmtDur } from '../lib/dur'

                                                         
function commandOf(t: ToolCallItem): string {
  const args = (t.arguments ?? {}) as Record<string, unknown>
  for (const k of ['command', 'cmd', 'path', 'query', 'pattern', 'url']) {
    const v = args[k]
    if (typeof v === 'string' && v.trim()) return v.trim()
  }
  return ''
}

function statusMeta(t: ToolCallItem) {
  switch (t.status) {
    case 'running':
      return { icon: '●', label: '执行中' }
    case 'error':
      return { icon: '✕', label: '失败' }
    default:
      return { icon: '✓', label: '完成' }
  }
}

export function ToolCallRow({ tool }: { tool: ToolCallItem }) {
  const [open, setOpen] = useState(false)
  const cmd = commandOf(tool)
  const { icon, label } = statusMeta(tool)
  const detailLines: string[] = []
  const args = tool.arguments as Record<string, unknown> | undefined
  if (args && Object.keys(args).length > 0) {
    detailLines.push(JSON.stringify(args, null, 2))
  }
  const resultSummary = tool.result?.summary || tool.result?.message || tool.message || ''
  return (
    <div
      className={`tool-row tool-${tool.status}`}
      title={`${tool.name} — ${label}`}
      onClick={() => setOpen(!open)}
      role="button"
      aria-expanded={open}
    >
      <span className="tool-status" aria-hidden="true">
        {icon}
      </span>
      <span className="tool-name">{tool.name}</span>
      {                                              }
      {tool.status !== 'running' && tool.durationMs != null && (
        <span className="tool-dur" title="工具执行耗时">{fmtDur(tool.durationMs / 1000)}</span>
      )}
      {tool.status === 'running' && tool.progress && (
        <span
          className={`tool-progress${tool.progress.warn ? ' tool-progress-warn' : ''}`}
          title="执行进度"
        >
          {tool.progress.warn
            ? `${tool.progress.warn === 'idle' ? '无输出' : '进展缓慢'} ${fmtDur(tool.progress.lastOutputAgoS)}`
            : `${fmtDur(tool.progress.elapsedS)} · ${tool.progress.lines} 行`}
        </span>
      )}
      {cmd && <code className="tool-cmd">{cmd}</code>}
      {open && (
        <div className="tool-detail">
          {detailLines.length > 0 && <pre className="tool-args">{detailLines.join('\n')}</pre>}
          {resultSummary && <div className="tool-result">{resultSummary}</div>}
        </div>
      )}
    </div>
  )
}

export function ToolCalls({ tools }: { tools?: ToolCallItem[] }) {
                                                  
                                                    
                      
  const [manualExpanded, setManualExpanded] = useState(false)
  if (!tools || tools.length === 0) return null
  const showAll = tools.length <= 3 || manualExpanded
  const doneCount = tools.filter((t) => t.status === 'done').length
  const errCount = tools.filter((t) => t.status === 'error').length
  const summary = `${tools.length} 次工具调用（${doneCount} 成功${errCount > 0 ? ` ${errCount} 失败` : ''}）`
  return (
    <div className="tool-calls">
      {tools.length > 3 && (
        <button className="tool-summary" onClick={() => setManualExpanded(!manualExpanded)}>
          {summary}
          {manualExpanded ? ' — 收起' : ' — 展开'}
        </button>
      )}
      {showAll && tools.map((t) => <ToolCallRow key={t.id} tool={t} />)}
    </div>
  )
}
