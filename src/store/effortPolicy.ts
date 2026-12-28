                                                                 
                                                                         
                               
  
                                                               
                                                    
                                                         
                                                                              
                         

export const EFFORT_ORDER = ['none', 'low', 'high', 'max'] as const
export type EffortLevel = (typeof EFFORT_ORDER)[number]

export const EFFORT_LABELS: Record<string, string> = {
  '': '默认',
  none: '关闭思考',
  low: '低',
  medium: '中',
  high: '高',
  max: '最高',
}

                                                          
                                                         
   
function thinkingMapEfforts(tm?: Record<string, unknown>): string[] | null {
  if (!tm || typeof tm !== 'object' || Array.isArray(tm)) return null
  const keys = Object.keys(tm)
  if (!keys.length) return null
  const wildcard = keys.includes('*')
  return EFFORT_ORDER.filter((e) => wildcard || keys.includes(e))
}

export function availableEfforts(providerId: string, model: string, apiFormat = 'chat_completions', modelReasoning?: { key?: string; options?: string[]; default?: string }, modelThinkingMap?: Record<string, unknown>): string[] {
  const declared = thinkingMapEfforts(modelThinkingMap)
  if (declared) return declared
  if (modelReasoning?.options?.length) return [...modelReasoning.options]
  if (apiFormat === 'responses') return [...EFFORT_ORDER]
  if (apiFormat === 'anthropic') return [...EFFORT_ORDER]
  const m = (model ?? '').toLowerCase()
  if (providerId === 'opencode-go') {
                                                                                       
                                                                             
    if (m.includes('glm-5.2') || m.includes('glm-5-2') || m.includes('glm-5p2')) return ['high', 'max']
    if (m.includes('north-mini-code')) return ['none', 'high']
    if (m.includes('deepseek-v4')) return [...EFFORT_ORDER]
    return ['none', 'low', 'high']
  }
  if (providerId === 'zhipu') {
    if (m.includes('glm-image')) return []
    if (m.includes('flash')) return ['low', 'high', 'max']
    if (m.includes('glm-')) return [...EFFORT_ORDER]
    return []
  }
  if (providerId === 'mimo') {
    if (!m.startsWith('mimo-v2.6')) return []
    return [...EFFORT_ORDER]
  }
  if (m.includes('deepseek')) return [...EFFORT_ORDER]
  return []
}

                                   
export function effortSupportsReasoning(providerId: string, model: string, apiFormat = 'chat_completions', modelReasoning?: { key?: string; options?: string[]; default?: string }, modelThinkingMap?: Record<string, unknown>): boolean {
  return availableEfforts(providerId, model, apiFormat, modelReasoning, modelThinkingMap).length > 0
}
