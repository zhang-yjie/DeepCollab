                                    
                                                                      
                                                   
                                                        
                                                  
                                                          
import type { CSSProperties } from 'react'
import { EFFORT_LABELS } from '../store/effortPolicy'

export function EffortSlider({ value, onChange, available, disabled }: {
  value: string
  onChange: (v: string) => void
  available: string[]
  disabled?: boolean
}) {
  const effActive = available.length > 0
  const options = available
                                             
  const resolved = value === '' ? (options[0] ?? '') : value
  const idx = options.indexOf(resolved)
  const mismatch = idx < 0
                                           
  const cur = mismatch ? options[options.length - 1] ?? '' : resolved
  const pct = options.length > 1 ? (mismatch ? 1 : idx / (options.length - 1)) * 100 : 0
  const lvl = mismatch ? 'na' : cur
  return (
    <span className={`effort-slider es-lvl-${lvl}${!effActive ? ' es-na' : ''}`}>
      {!effActive ? (
        <span className="es-na-tip" title="该模型不支持思考档位，档位参数不会发送（§14.7）">档位不生效</span>
      ) : (
        <>
          <input
            type="range"
            min={0}
            max={options.length - 1}
            step={1}
            value={mismatch ? options.length - 1 : idx}
            onChange={(e) => onChange(options[Number(e.target.value)])}
            disabled={disabled}
            aria-label="思考档位"
            style={{ '--fill': `${pct}%` } as CSSProperties}
          />
          <span
            className={`es-val${mismatch ? ' es-val-na' : ''}`}
            title={mismatch ? `当前档位「${EFFORT_LABELS[resolved] ?? resolved}」不在该模型支持集内，后端不会发送` : undefined}
          >
            {mismatch ? `${EFFORT_LABELS[resolved] ?? resolved}⚠` : EFFORT_LABELS[cur]}
          </span>
        </>
      )}
    </span>
  )
}
