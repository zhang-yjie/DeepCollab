import { describe, expect, it } from 'vitest'
import { resolveAtRole } from '../lib/atRole'

describe('resolveAtRole', () => {
  it('默认中文标签解析为角色 key 并剥离前缀', () => {
    expect(resolveAtRole('@专家 帮我看看')).toEqual({ role: 'expert', rest: '帮我看看' })
    expect(resolveAtRole('@牛马，检查一下')).toEqual({ role: 'worker', rest: '检查一下' })
  })

  it('英文 key 解析不受影响', () => {
    expect(resolveAtRole('@expert go')).toEqual({ role: 'expert', rest: 'go' })
    expect(resolveAtRole('@worker 检查')).toEqual({ role: 'worker', rest: '检查' })
  })

  it('自定义名映射到对应角色', () => {
    const names = { expert: '军师', main: '老板' }
    expect(resolveAtRole('@军师 上分', names)).toEqual({ role: 'expert', rest: '上分' })
    expect(resolveAtRole('@老板 开会', names)).toEqual({ role: 'main', rest: '开会' })
  })

  it('默认标签在传入自定义名后仍可解析', () => {
    expect(resolveAtRole('@专家 在吗', { expert: '军师' })).toEqual({ role: 'expert', rest: '在吗' })
  })

  it('未知 @ 前缀不解析为角色', () => {
    expect(resolveAtRole('@路人 甲').role).toBeNull()
  })

  it('纯 @角色 剥离后回退默认指令', () => {
    expect(resolveAtRole('@专家')).toEqual({ role: 'expert', rest: '开始执行' })
  })

  it('长自定义名不被短名抢先匹配', () => {
    expect(resolveAtRole('@专家助理 来', { expert: '专家助理' })).toEqual({ role: 'expert', rest: '来' })
  })
})
