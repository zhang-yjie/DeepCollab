import fs from 'node:fs'
import net from 'node:net'

const PORTS_CFG = JSON.parse(fs.readFileSync(new URL('./ports.json', import.meta.url), 'utf8'))
const PORTS = [PORTS_CFG.dev.backend, PORTS_CFG.dev.frontend]

function portOpen(port, timeout = 800) {
  return new Promise((resolve) => {
    const sock = net.connect({ port, host: '127.0.0.1' })
    const done = (ok) => { sock.destroy(); resolve(ok) }
    sock.setTimeout(timeout, () => done(false))
    sock.once('connect', () => done(true))
    sock.once('error', () => done(false))
  })
}

const listening = await Promise.all(PORTS.map((p) => portOpen(p)))
if (listening.every(Boolean)) {
  console.log(`[check_running] Deep Collab is already running (ports ${PORTS.join(', ')}). Skip launch.`)
  process.exit(1)
}
process.exit(0)
