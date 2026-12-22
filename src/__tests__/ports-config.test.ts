import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { API_BASE, WS_URL } from '../backend-url'
import { API_BASE as API_BASE_VIA_API } from '../api'

const ROOT = process.cwd()
const read = (rel: string) => readFileSync(resolve(ROOT, rel), 'utf8')
const ports = JSON.parse(read('scripts/ports.json'))

describe('端口配置单一真源', () => {
  it('ports.json 定义开发 8700 与生产 8765', () => {
    expect(ports.dev.backend).toBe(8700)
    expect(ports.dev.frontend).toBe(5173)
    expect(ports.prod.backend).toBe(8765)
  })

  it('kill_ports.mjs 默认只清理开发端口，绝不碰生产端口', () => {
    const src = read('scripts/kill_ports.mjs')
    expect(src).toContain('ports.json')
    expect(src).toContain('PORTS_CFG.dev.backend')
    expect(src).toContain('PORTS_CFG.dev.frontend')
    expect(src).not.toMatch(/\b8765\b/)
  })

  it('package.json 的开发脚本使用开发端口', () => {
    const pkg = JSON.parse(read('package.json'))
    expect(pkg.scripts.dev).toContain('--port 8700')
    expect(pkg.scripts['dev:backend']).toContain('--port 8700')
    expect(pkg.scripts.dev).not.toMatch(/\b8765\b/)
    expect(pkg.scripts['dev:backend']).not.toMatch(/\b8765\b/)
  })

  it('vite.config.ts 从 ports.json 注入双端口', () => {
    const src = read('vite.config.ts')
    expect(src).toContain('scripts/ports.json')
    expect(src).toContain('__DEV_BACKEND_PORT__')
    expect(src).toContain('__PROD_BACKEND_PORT__')
    expect(src).not.toMatch(/port:\s*\d+/)
  })

  it('electron 主进程按启动模式取端口，生产仍走 8765', () => {
    const src = read('electron/main.cjs')
    expect(src).toContain('isProd ? PORTS_CFG.prod.backend : PORTS_CFG.dev.backend')
    expect(src).not.toContain('127.0.0.1:8765')
    expect(src).not.toContain('kill_ports.mjs 8765')
    expect(src).toMatch(/port: backendPort/)
  })

  it('测试脚本通过环境变量读取端口且默认开发端口', () => {
    for (const rel of ['scripts/soak_test.py', 'tests/live/test_e2e_live.py']) {
      const src = read(rel)
      expect(src).toContain('DEEPCOLLAB_BACKEND_PORT')
      expect(src).toContain('"8700"')
      expect(src).not.toMatch(/\b8765\b/)
    }
  })

  it('前端在开发/测试模式下指向开发端口', () => {
    expect(API_BASE).toBe(`http://127.0.0.1:${ports.dev.backend}`)
    expect(WS_URL).toBe(`ws://127.0.0.1:${ports.dev.backend}/ws/chat`)
  })

  it('前端兜底端口与 ports.json 保持一致', () => {
    const src = read('src/backend-url.ts')
    expect(src).toContain(`FALLBACK_DEV_PORT = ${ports.dev.backend}`)
    expect(src).toContain(`FALLBACK_PROD_PORT = ${ports.prod.backend}`)
  })

  it('api.ts 重新导出的 API_BASE 与端口模块一致', () => {
    expect(API_BASE_VIA_API).toBe(API_BASE)
  })

  it('启动守卫在开发端口均被监听时阻止重复启动', () => {
    const guard = read('scripts/check_running.mjs')
    expect(guard).toContain('ports.json')
    expect(guard).toContain('PORTS_CFG.dev.backend')
    expect(guard).toContain('PORTS_CFG.dev.frontend')
    expect(guard).not.toMatch(/\b8765\b/)

    const pkg = JSON.parse(read('package.json'))
    const devScript = pkg.scripts.dev as string
    expect(devScript.indexOf('check_running.mjs')).toBeGreaterThanOrEqual(0)
    expect(devScript.indexOf('check_running.mjs')).toBeLessThan(devScript.indexOf('kill_ports.mjs'))

    expect(read('start_deep_collab.bat')).toContain('check_running.mjs')

    const electron = read('electron/main.cjs')
    expect(electron).toContain('requestSingleInstanceLock')
    expect(electron).toContain('second-instance')
  })
})
