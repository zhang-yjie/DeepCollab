                                                              
                                                 
                                                                        
import { API_BASE, WS_URL } from './backend-url'

export { API_BASE, WS_URL }

                                                              
                                                           
const DEFAULT_FETCH_TIMEOUT_MS = 15_000

                                                     
export function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  return fetch(`${API_BASE}${path}`, init?.signal ? init : { ...init, signal: AbortSignal.timeout(DEFAULT_FETCH_TIMEOUT_MS) })
}


export interface SkillItem {
  id: string
  name: string
  description: string
  version: string
  kind: string
  origin: 'builtin' | 'user'
  disabled: boolean
  active_instances: number
  template_of?: string
  triggers?: string[]
  status?: string
  errors?: string[]
}

export interface SkillsResponse {
  ok: boolean
  skills: SkillItem[]
  load_errors: SkillItem[]
  state_file_error?: string
  user_dir?: string
  error?: string
}

async function errPayload(r: Response): Promise<string> {
  try {
    const data = await r.json()
    return String(data.message || data.error || `HTTP ${r.status}`)
  } catch {
    return `HTTP ${r.status}`
  }
}

export async function fetchSkills(): Promise<SkillsResponse> {
  try {
    const r = await apiFetch('/api/skills')
    if (!r.ok) return { ok: false, skills: [], load_errors: [], error: await errPayload(r) }
    return await r.json()
  } catch (e) {
    return { ok: false, skills: [], load_errors: [], error: String(e) }
  }
}

export async function reloadSkills(): Promise<{ ok: boolean; error?: string }> {
  try {
    const r = await apiFetch('/api/skills/reload', { method: 'POST' })
    if (!r.ok) return { ok: false, error: await errPayload(r) }
    return await r.json()
  } catch (e) {
    return { ok: false, error: String(e) }
  }
}

export async function setSkillState(id: string, enabled: boolean): Promise<{ ok: boolean; error?: string }> {
  try {
    const r = await apiFetch(`/api/skills/${encodeURIComponent(id)}/state`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    })
    if (!r.ok) return { ok: false, error: await errPayload(r) }
    return await r.json()
  } catch (e) {
    return { ok: false, error: String(e) }
  }
}

export async function deleteSkill(id: string): Promise<{ ok: boolean; error?: string }> {
  try {
    const r = await apiFetch(`/api/skills/${encodeURIComponent(id)}`, { method: 'DELETE' })
    if (!r.ok) return { ok: false, error: await errPayload(r) }
    return await r.json()
  } catch (e) {
    return { ok: false, error: String(e) }
  }
}

export interface DbTestResponse {
  ok: boolean
  message?: string
  version?: string
  database?: string
  account?: string
  elapsed_ms?: number
}

export async function testDatabaseConnection(payload: Record<string, unknown>): Promise<DbTestResponse> {
  try {
    const r = await apiFetch('/api/database/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    if (!r.ok) return { ok: false, message: await errPayload(r) }
    return await r.json()
  } catch (e) {
    return { ok: false, message: String(e) }
  }
}

export interface McpServerStatus {
  server: string
  label: string
  enabled: boolean
  transport: string
  url: string
  resolved_url: string
  executable: string
  args: string[]
  call_timeout_s: number
  env_keys: string[]
  env_masked: Record<string, string>
  connected: boolean
  pid: number | null
  tools: string[]
  stderr_tail: string[]
  last_error: string
}

export interface McpServerSpec {
  id: string
  label: string
  transport: 'stdio' | 'http'
  url?: string
  executable: string
  args: string[]
  env: Record<string, string>
  call_timeout_s: number
  enabled: boolean
}

export interface McpDiscoveredServer {
  url: string
  port: number
  name: string
  version: string
}

export interface McpServersResponse {
  ok: boolean
  servers: McpServerStatus[]
  error?: string
}

export interface McpSaveResponse {
  ok: boolean
  servers?: McpServerStatus[]
  disconnected?: string[]
  error?: string
}

export interface McpConnectResult {
  ok: boolean
  server: string
  status?: string
  detail?: string
  error?: string
  tools?: string[]
  url?: string
}

export interface McpConnectAllResponse {
  ok: boolean
  results: McpConnectResult[]
  error?: string
}

export async function discoverMcpServers(): Promise<{ ok: boolean; servers: McpDiscoveredServer[]; error?: string }> {
  try {
    const r = await apiFetch('/api/mcp/discover', { method: 'POST' })
    if (!r.ok) return { ok: false, servers: [], error: await errPayload(r) }
    const data = await r.json()
    return { ok: true, servers: Array.isArray(data?.servers) ? data.servers : [] }
  } catch (e) {
    return { ok: false, servers: [], error: String(e) }
  }
}

export async function fetchMcpServers(): Promise<McpServersResponse> {
  try {
    const r = await apiFetch('/api/mcp/servers')
    if (!r.ok) return { ok: false, servers: [], error: await errPayload(r) }
    const data = await r.json()
    return { ok: true, servers: Array.isArray(data?.servers) ? data.servers : [] }
  } catch (e) {
    return { ok: false, servers: [], error: String(e) }
  }
}

export async function saveMcpServers(servers: McpServerSpec[]): Promise<McpSaveResponse> {
  try {
    const r = await apiFetch('/api/mcp/servers', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ servers }),
    })
    if (!r.ok) return { ok: false, error: await errPayload(r) }
    return await r.json()
  } catch (e) {
    return { ok: false, error: String(e) }
  }
}

export async function connectMcpServer(id: string, confirmed = false): Promise<McpConnectResult> {
  try {
    const r = await apiFetch(`/api/mcp/servers/${encodeURIComponent(id)}/connect`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirmed }),
    })
    if (!r.ok) return { ok: false, server: id, status: 'http_error', error: await errPayload(r) }
    return await r.json()
  } catch (e) {
    return { ok: false, server: id, status: 'http_error', error: String(e) }
  }
}

export async function disconnectMcpServer(id: string): Promise<{ ok: boolean; disconnected?: boolean; error?: string }> {
  try {
    const r = await apiFetch(`/api/mcp/servers/${encodeURIComponent(id)}/disconnect`, { method: 'POST' })
    if (!r.ok) return { ok: false, error: await errPayload(r) }
    return await r.json()
  } catch (e) {
    return { ok: false, error: String(e) }
  }
}

export async function connectAllMcpServers(confirmed = false): Promise<McpConnectAllResponse> {
  try {
    const r = await apiFetch('/api/mcp/servers/connect-all', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirmed }),
    })
    if (!r.ok) return { ok: false, results: [], error: await errPayload(r) }
    return await r.json()
  } catch (e) {
    return { ok: false, results: [], error: String(e) }
  }
}
