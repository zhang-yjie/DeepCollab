                                              
                                                         
import { describe, expect, it } from 'vitest'
import { availableEfforts, effortSupportsReasoning, EFFORT_ORDER } from '../store/effortPolicy'

describe('availableEfforts', () => {
  it('官方 deepseek 系：全档位（none/low/high/max）', () => {
    expect(availableEfforts('deepseek', 'deepseek-v4-flash')).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('deepseek', 'deepseek-v4-pro')).toEqual([...EFFORT_ORDER])
  })

  it('官方 zhipu GLM：glm-5.2 全档位，flash 系仅 low/high/max，生图无档位', () => {
    expect(availableEfforts('zhipu', 'glm-5.2')).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('zhipu', 'glm-5.3-flash')).toEqual(['low', 'high', 'max'])
    expect(availableEfforts('zhipu', 'glm-image')).toEqual([])
  })

  it('opencode-go glm-5.2：仅 high/max（opencode 特判）', () => {
    expect(availableEfforts('opencode-go', 'glm-5.2')).toEqual(['high', 'max'])
    expect(availableEfforts('opencode-go', 'glm-5-2')).toEqual(['high', 'max'])
  })

  it('opencode-go north-mini-code：仅 none/high', () => {
    expect(availableEfforts('opencode-go', 'north-mini-code-free')).toEqual(['none', 'high'])
  })

  it('opencode-go deepseek-v4：全档位（opencode +max，none=官方关闭思考语义）', () => {
    expect(availableEfforts('opencode-go', 'deepseek-v4-flash')).toEqual([...EFFORT_ORDER])
  })

  it('opencode-go 其余模型（mimo/kimi/glm-5.1）：none/low/high（无 medium）', () => {
    expect(availableEfforts('opencode-go', 'mimo-v2.5')).toEqual(['none', 'low', 'high'])
    expect(availableEfforts('opencode-go', 'kimi-k2.7-code')).toEqual(['none', 'low', 'high'])
    expect(availableEfforts('opencode-go', 'glm-5.1')).toEqual(['none', 'low', 'high'])
  })

  it('responses 端点：任何模型全档位（后端原样透传 reasoning.effort）', () => {
    expect(availableEfforts('opencode-go', 'mimo-v2.5', 'responses')).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('whatever', 'unknown-model', 'responses')).toEqual([...EFFORT_ORDER])
  })

  it('anthropic 端点：任何模型全档位（后端翻译为 output_config.effort）', () => {
    expect(availableEfforts('deepseek-local', 'deepseek-v4-flash-local', 'anthropic')).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('', '', 'anthropic')).toEqual([...EFFORT_ORDER])
    expect(effortSupportsReasoning('', '', 'anthropic')).toBe(true)
  })

  it('其他供应商 + 非 deepseek：无档位（后端不传参数）', () => {
    expect(availableEfforts('glm-custom', 'glm-5.2')).toEqual([])
    expect(availableEfforts('opencode-zen', 'mimo-v2.5-free')).toEqual([])
    expect(availableEfforts('', '')).toEqual([])
  })

  it('官方 mimo：仅 mimo-v2.6 系全档位（none=关闭思考，low/high/max=开思考）', () => {
    expect(availableEfforts('mimo', 'mimo-v2.5')).toEqual([])
    expect(availableEfforts('mimo', 'mimo-v2.5-pro')).toEqual([])
    expect(availableEfforts('mimo', 'mimo-v2.6-flash')).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('mimo', 'mimo-v2.6-pro-ultraspeed')).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('mimo', 'mimo-tts-1')).toEqual([])
  })

  it('模型自定义推理档位入参：options 直接作为滑块可选项（覆盖内置规则）', () => {
    const reasoning = { key: 'thinking_level', options: ['off', 'low', 'high'], default: 'high' }
                                             
    expect(availableEfforts('glm-custom', 'glm-5.2', 'chat_completions', reasoning)).toEqual(['off', 'low', 'high'])
                                        
    expect(availableEfforts('deepseek', 'deepseek-v4-flash', 'chat_completions', reasoning)).toEqual(['off', 'low', 'high'])
  })

  it('模型自定义推理档位入参：options 为空时不生效（走内置规则）', () => {
    expect(availableEfforts('glm-custom', 'glm-5.2', 'chat_completions', { key: 'x', options: [], default: 'high' })).toEqual([])
    expect(availableEfforts('glm-custom', 'glm-5.2', 'chat_completions', undefined)).toEqual([])
  })

  it('模型 thinking_map（配置声明）：键即可选档位，优先于 provider 级默认', () => {
    const mimoMap = {
      none: { thinking: { type: 'disabled' } },
      low: { thinking: { type: 'enabled' } },
      high: { thinking: { type: 'enabled' } },
      max: { thinking: { type: 'enabled' } },
    }
    expect(availableEfforts('mimo', 'mimo-v2.6-flash', 'chat_completions', undefined, mimoMap)).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('glm-custom', 'glm-5.2', 'chat_completions', undefined, { high: {}, max: {} })).toEqual(['high', 'max'])
    expect(availableEfforts('opencode-go', 'glm-5.1', 'chat_completions', undefined, { none: {}, low: {}, high: {} })).toEqual(['none', 'low', 'high'])
    expect(availableEfforts('mimo', 'mimo-v2.6-flash', 'chat_completions', undefined, { '*': {} })).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('mimo', 'mimo-v2.6-flash', 'responses', undefined, { high: {} })).toEqual(['high'])
  })

  it('thinking_map 为空/缺失时退回 provider 级默认', () => {
    expect(availableEfforts('mimo', 'mimo-v2.6-flash', 'chat_completions', undefined, {})).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('mimo', 'mimo-v2.6-flash', 'chat_completions', undefined, undefined)).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('zhipu', 'glm-5.3-flash', 'chat_completions', undefined, {})).toEqual(['low', 'high', 'max'])
    expect(availableEfforts('mimo', 'mimo-v2.5', 'chat_completions', undefined, {})).toEqual([])
  })

  it('thinking_map 与 reasoning.options 同时存在：thinking_map 优先（与后端一致）', () => {
    const reasoning = { key: 'thinking_level', options: ['off', 'low', 'high'], default: 'high' }
    expect(availableEfforts('glm-custom', 'glm-5.2', 'chat_completions', reasoning, { high: {}, max: {} })).toEqual(['high', 'max'])
  })

  it('thinking_map 缺失/为空时回退 reasoning.options', () => {
    const reasoning = { key: 'thinking_level', options: ['off', 'low', 'high'], default: 'high' }
    expect(availableEfforts('glm-custom', 'glm-5.2', 'chat_completions', reasoning, {})).toEqual(['off', 'low', 'high'])
    expect(availableEfforts('glm-custom', 'glm-5.2', 'chat_completions', reasoning, undefined)).toEqual(['off', 'low', 'high'])
  })

  it('responses / anthropic 端点：模型 thinking_map / reasoning.options 优先于协议全档位', () => {
    const reasoning = { key: 'reasoning.effort', options: ['low', 'high'], default: 'high' }
    expect(availableEfforts('glm-custom', 'glm-5.2', 'responses', reasoning, { high: {}, max: {} })).toEqual(['high', 'max'])
    expect(availableEfforts('glm-custom', 'glm-5.2', 'anthropic', reasoning, undefined)).toEqual(['low', 'high'])
    expect(availableEfforts('glm-custom', 'glm-5.2', 'responses', undefined, { high: {}, max: {} })).toEqual(['high', 'max'])
    expect(availableEfforts('glm-custom', 'glm-5.2', 'anthropic', undefined, { high: {}, max: {} })).toEqual(['high', 'max'])
  })

  it('responses / anthropic 端点：未配置模型 thinking_map / reasoning 时全档位（协议内置规则）', () => {
    expect(availableEfforts('glm-custom', 'glm-5.2', 'responses')).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('glm-custom', 'glm-5.2', 'anthropic')).toEqual([...EFFORT_ORDER])
    expect(availableEfforts('opencode-go', 'mimo-v2.5', 'responses', undefined, {})).toEqual([...EFFORT_ORDER])
  })
})

describe('effortSupportsReasoning', () => {
  it('与 availableEfforts 一致', () => {
    expect(effortSupportsReasoning('deepseek', 'deepseek-v4-flash')).toBe(true)
    expect(effortSupportsReasoning('opencode-go', 'glm-5.2')).toBe(true)
    expect(effortSupportsReasoning('opencode-go', 'mimo-v2.5')).toBe(true)
    expect(effortSupportsReasoning('opencode-zen', 'mimo-v2.5-free')).toBe(false)
    expect(effortSupportsReasoning('glm-custom', 'glm-5.2')).toBe(false)
    expect(effortSupportsReasoning('zhipu', 'glm-5.2')).toBe(true)
    expect(effortSupportsReasoning('zhipu', 'glm-5.3-flash')).toBe(true)
    expect(effortSupportsReasoning('zhipu', 'glm-image')).toBe(false)
    expect(effortSupportsReasoning('mimo', 'mimo-v2.5')).toBe(false)
    expect(effortSupportsReasoning('mimo', 'mimo-v2.6-flash')).toBe(true)
    expect(effortSupportsReasoning('mimo', 'mimo-tts-1')).toBe(false)
  })

  it('模型自定义推理档位入参：options 非空即视为支持', () => {
    const reasoning = { key: 'thinking_level', options: ['off', 'low', 'high'], default: 'high' }
    expect(effortSupportsReasoning('glm-custom', 'glm-5.2', 'chat_completions', reasoning)).toBe(true)
  })
})
