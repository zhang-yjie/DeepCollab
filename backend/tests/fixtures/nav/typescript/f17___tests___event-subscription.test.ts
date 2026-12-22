// @vitest-environment node
                                                           
                                                        
                                       
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

const APP = join(process.cwd(), 'src', 'App.tsx')

function extractCases(src: string): Set<string> {
                                      
  const cases = new Set<string>()
  const re = /case\s+'([^']+)':/g
  let m: RegExpExecArray | null
  while ((m = re.exec(src)) !== null) cases.add(m[1])
  return cases
}

function extractSubscriptions(src: string): Set<string> {
                                       
  const subs = new Set<string>()
  const re = /useWsEvent\(\s*'([^']+)'\s*,\s*onEvent/g
  let m: RegExpExecArray | null
  while ((m = re.exec(src)) !== null) subs.add(m[1])
  return subs
}

describe('App.tsx 事件订阅与分发一致性（v3.46.4）', () => {
  const src = readFileSync(APP, 'utf-8')
  const cases = extractCases(src)
  const subs = extractSubscriptions(src)

  it('onEvent 的所有 case 都有 useWsEvent 订阅（有 case 无订阅 = 事件静默丢失）', () => {
    const missing = [...cases].filter((c) => !subs.has(c))
    expect(missing).toEqual([])
  })

  it('关键确认事件已订阅：assistant_message（正文确认）/ plan_confirm_request / done / error', () => {
    for (const k of ['assistant_message', 'plan_confirm_request', 'done', 'error', 'pipeline_abort']) {
      expect(subs.has(k), `应订阅 ${k}`).toBe(true)
    }
  })
})
