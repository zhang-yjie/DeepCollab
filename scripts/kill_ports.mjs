// scripts/kill_ports.mjs — npm run dev 前置：清理残留端口进程（跨平台）
// 背景：Windows 上 concurrently 的 SIGTERM 对 uvicorn/vite 子进程不彻底，
// 残留进程占住开发端口 → 新 dev 起不来或端口漂移 → Electron 窗口白屏。
// 用法：node scripts/kill_ports.mjs [port...]（默认读 scripts/ports.json 的开发端口，绝不碰生产端口）
import { execSync } from 'node:child_process'
import fs from 'node:fs'
import net from 'node:net'

const PORTS_FILE = new URL('./ports.json', import.meta.url)
const PORTS_CFG = JSON.parse(fs.readFileSync(PORTS_FILE, 'utf8'))
const DEV_PORTS = [PORTS_CFG.dev.backend, PORTS_CFG.dev.frontend]

const PORTS = process.argv.slice(2).map(Number).filter(Boolean).length
  ? process.argv.slice(2).map(Number)
  : DEV_PORTS

function pidsOnPort(port) {
  if (process.platform === 'win32') {
    const out = execSync(`netstat -ano -p tcp`, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })
    return out.split(/\r?\n/)
      .filter((l) => l.includes(`:${port}`) && l.includes('LISTENING'))
      .map((l) => l.trim().split(/\s+/).pop())
      .filter((p) => p && p !== '0')
  }
  // POSIX
  try {
    return execSync(`lsof -ti tcp:${port}`, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })
      .split(/\s+/).filter(Boolean)
  } catch {
    return []
  }
}

function killPid(pid) {
  if (process.platform === 'win32') {
    execSync(`taskkill /F /PID ${pid}`, { stdio: 'ignore' })
  } else {
    execSync(`kill -9 ${pid}`, { stdio: 'ignore' })
  }
}

for (const port of PORTS) {
  const pids = [...new Set(pidsOnPort(port))]
  for (const pid of pids) {
    try {
      killPid(pid)
      console.log(`[kill_ports] port ${port}: killed pid ${pid}`)
    } catch {
      console.log(`[kill_ports] port ${port}: failed to kill pid ${pid} (skip)`)
    }
  }
}

// 轮询确认端口已释放（最多 5s）
async function waitFree(port) {
  for (let i = 0; i < 25; i++) {
    const free = await new Promise((resolve) => {
      const s = net.connect({ port, host: '127.0.0.1' })
      s.once('connect', () => { s.destroy(); resolve(false) })
      s.once('error', () => resolve(true))
    })
    if (free) return
    await new Promise((r) => setTimeout(r, 200))
  }
}

await Promise.all(PORTS.map(waitFree))
console.log('[kill_ports] ports free:', PORTS.join(', '))
