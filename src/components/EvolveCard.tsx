                                                    
                                
import React, { useState } from 'react'

interface EvolveChange {
  file: string
  diff: string
  reason: string
}

interface EvolvePlan {
  summary: string
  label: string
  changes: EvolveChange[]
}

interface Props {
  plan: EvolvePlan
  convId: string
  onApply: (plan: EvolvePlan) => void
  onEdit?: (plan: EvolvePlan) => void
  onRegenerate?: () => void
  isApplying?: boolean
}

export const EvolveCard: React.FC<Props> = ({ plan, onApply, onEdit, onRegenerate, isApplying }) => {
  const [expanded, setExpanded] = useState(false)
  const [expandedFile, setExpandedFile] = useState<number | null>(null)

  const changes = plan.changes || []

  return (
    <div className="evolve-card">
      <div className="evolve-card-header">
        <span className="evolve-icon">🤖</span>
        <span className="evolve-title">AI 代码修改计划</span>
      </div>

      <div className="evolve-card-body">
        <div className="evolve-problem">
          <strong>问题：</strong>{plan.summary}
        </div>

        <div className="evolve-files">
          <div
            className="evolve-files-header"
            onClick={() => setExpanded(!expanded)}
          >
            📄 改动文件（{changes.length} 个）
            <span className="evolve-expand-arrow">{expanded ? '▼' : '▶'}</span>
          </div>

          {expanded && (
            <ul className="evolve-files-list">
              {changes.map((ch, i) => {
                const diffLines = ch.diff.split('\n')
                const addedLines = diffLines.filter(l => l.startsWith('+') && !l.startsWith('+++')).length
                const removedLines = diffLines.filter(l => l.startsWith('-') && !l.startsWith('---')).length
                return (
                  <li key={i} className="evolve-file-item">
                    <div
                      className="evolve-file-name"
                      onClick={() => setExpandedFile(expandedFile === i ? null : i)}
                    >
                      <span className="evolve-file-icon">📄</span>
                      <span className="evolve-file-path">{ch.file}</span>
                      <span className="evolve-file-stats">
                        +{addedLines} -{removedLines} 行
                      </span>
                      <span className="evolve-file-reason">{ch.reason}</span>
                      <span className="evolve-expand-arrow">
                        {expandedFile === i ? '▼' : '▶'}
                      </span>
                    </div>
                    {expandedFile === i && (
                      <pre className="evolve-diff-preview">
                        <code>{ch.diff.slice(0, 2000)}{ch.diff.length > 2000 ? '\n...（截断）' : ''}</code>
                      </pre>
                    )}
                  </li>
                )
              })}
            </ul>
          )}
        </div>

        <div className="evolve-warning">
          ⚠️ 一键优化将修改后端源码并重启，存在一定风险。测试不通过会自动回滚，但无法保证 100% 覆盖。
        </div>
      </div>

      <div className="evolve-card-actions">
        {onEdit && (
          <button className="evolve-btn evolve-btn-edit" onClick={() => onEdit(plan)} disabled={isApplying}>
            ✏️ 编辑计划
          </button>
        )}
        {onRegenerate && (
          <button className="evolve-btn evolve-btn-regen" onClick={onRegenerate} disabled={isApplying}>
            🔄 重新生成
          </button>
        )}
        <button
          className="evolve-btn evolve-btn-apply"
          onClick={() => onApply(plan)}
          disabled={isApplying}
        >
          {isApplying ? '⏳ 执行中...' : '⚡一键优化'}
        </button>
      </div>
    </div>
  )
}
