import { forwardRef, useCallback, useEffect, useImperativeHandle, useState } from 'react'
import {
  connectAllMcpServers,
  connectMcpServer,
  discoverMcpServers,
  disconnectMcpServer,
  fetchMcpServers,
  saveMcpServers,
  type McpServerSpec,
  type McpServerStatus,
} from '../api'
import { confirmDialog, toast } from '../store/dialog'
import { enqueueSave } from '../lib/saveQueue'

const EXECUTABLES = ['npx', 'npm', 'node', 'uvx', 'uv', 'python', 'python3', 'py']
const DEFAULT_TIMEOUT = 120
const CONNECT_ALL_KEY = '__all__'

interface Draft {
  key: string
  id: string
  label: string
  transport: 'stdio' | 'http'
  url: string
  executable: string
  argsText: string
  envText: string
  callTimeout: string
  enabled: boolean
  isNew: boolean
}

let draftSeq = 0

function nextKey(): string {
  draftSeq += 1
  return `mcp-draft-${draftSeq}`
}

function parseArgs(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
}

function parseEnv(text: string): Record<string, string> {
  const out: Record<string, string> = {}
  for (const line of text.split('\n')) {
    const trimmed = line.trim()
    if (!trimmed) continue
    const pos = trimmed.indexOf('=')
    const key = (pos < 0 ? trimmed : trimmed.slice(0, pos)).trim()
    if (!key) continue
    out[key] = pos < 0 ? '' : trimmed.slice(pos + 1).trim()
  }
  return out
}

function statusToDraft(status: McpServerStatus): Draft {
  return {
    key: nextKey(),
    id: status.server,
    label: status.label || status.server,
    transport: status.transport === 'http' ? 'http' : 'stdio',
    url: status.url || '',
    executable: status.executable || 'npx',
    argsText: (status.args ?? []).join('\n'),
    envText: Object.entries(status.env_masked ?? {})
      .map(([key, value]) => `${key}=${value}`)
      .join('\n'),
    callTimeout: String(status.call_timeout_s || DEFAULT_TIMEOUT),
    enabled: status.enabled,
    isNew: false,
  }
}

function emptyDraft(): Draft {
  return {
    key: nextKey(),
    id: '',
    label: '',
    transport: 'stdio',
    url: '',
    executable: 'npx',
    argsText: '',
    envText: '',
    callTimeout: String(DEFAULT_TIMEOUT),
    enabled: true,
    isNew: true,
  }
}

function toSpec(draft: Draft): McpServerSpec {
  const isHttp = draft.transport === 'http'
  return {
    id: draft.id.trim(),
    label: draft.label.trim() || draft.id.trim(),
    transport: draft.transport,
    url: isHttp ? draft.url.trim() : '',
    executable: isHttp ? '' : draft.executable.trim(),
    args: isHttp ? [] : parseArgs(draft.argsText),
    env: isHttp ? {} : parseEnv(draft.envText),
    call_timeout_s: Number(draft.callTimeout) || DEFAULT_TIMEOUT,
    enabled: draft.enabled,
  }
}

export interface McpPanelHandle {
  save: () => Promise<string>
}

export const McpPanel = forwardRef<McpPanelHandle>(function McpPanel(_props, ref) {
  const [servers, setServers] = useState<McpServerStatus[]>([])
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [loading, setLoading] = useState(false)
  const [busyId, setBusyId] = useState('')
  const [discovering, setDiscovering] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const load = useCallback(async (reset: boolean) => {
    setLoading(true)
    try {
      const r = await fetchMcpServers()
      if (!r.ok) {
        setError(r.error || 'MCP 配置加载失败')
        return
      }
      setError('')
      setServers(r.servers)
      if (reset) setDrafts(r.servers.map(statusToDraft))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load(true)
  }, [load])

  const patchDraft = (key: string, patch: Partial<Draft>) => {
    setDrafts((prev) => prev.map((d) => (d.key === key ? { ...d, ...patch } : d)))
  }

  const persist = useCallback(async (silent = false): Promise<string> => {
    setNotice('')
    const r = await enqueueSave(() => saveMcpServers(drafts.map(toSpec)))
    if (!r.ok) {
      const message = r.error || '保存失败'
      setError(message)
      return message
    }
    setError('')
    if (r.servers) setServers(r.servers)
    const gone = r.disconnected ?? []
    if (gone.length > 0) {
      setNotice(`已保存；已断开：${gone.join('、')}`)
    } else if (!silent) {
      setNotice('已保存')
      toast('MCP 配置已保存', 'success')
    }
    return ''
  }, [drafts])

  useImperativeHandle(ref, () => ({ save: () => persist() }), [persist])

  const doConnect = async (rawId: string) => {
    const id = rawId.trim()
    if (!id) {
      setError('请先填写服务 ID 再连接')
      return
    }
    if (await persist(true)) return
    setBusyId(id)
    setError('')
    try {
      let r = await connectMcpServer(id, false)
      if (r.status === 'confirm_required') {
        const ok = await confirmDialog({
          title: '确认启动 MCP 服务',
          message: r.detail || `确认启动 MCP 服务「${id}」？`,
          okText: '确认启动',
        })
        if (!ok) return
        r = await connectMcpServer(id, true)
      }
      if (!r.ok) {
        setError(r.error || `连接失败：${id}`)
        return
      }
      toast(`MCP 服务「${id}」已连接`, 'success')
    } finally {
      setBusyId('')
      await load(false)
    }
  }

  const doDisconnect = async (rawId: string) => {
    const id = rawId.trim()
    if (!id) return
    setBusyId(id)
    setError('')
    try {
      const r = await disconnectMcpServer(id)
      if (!r.ok) {
        setError(r.error || `断开失败：${id}`)
        return
      }
      toast(`MCP 服务「${id}」已断开`, 'info')
    } finally {
      setBusyId('')
      await load(false)
    }
  }

  const doDiscover = async (key: string) => {
    setDiscovering(key)
    setError('')
    setNotice('')
    try {
      const r = await discoverMcpServers()
      if (!r.ok) {
        setError(r.error || '探测本机 MCP 端点失败')
        return
      }
      if (r.servers.length === 0) {
        setError('未发现本机 MCP 端点，请确认 IDE 的 MCP Server 已启用')
        return
      }
      const first = r.servers[0]
      patchDraft(key, { url: first.url })
      setNotice(`已发现 ${r.servers.length} 个端点，已填入 ${first.name}（${first.url}）`)
    } finally {
      setDiscovering('')
    }
  }

  const doConnectAll = async () => {
    if (await persist(true)) return
    setBusyId(CONNECT_ALL_KEY)
    setError('')
    try {
      const r = await connectAllMcpServers(false)
      if (!r.ok) {
        setError(r.error || '批量连接失败')
        return
      }
      const pending = r.results.filter((item) => item.status === 'confirm_required')
      const failed = r.results.filter((item) => !item.ok && item.status !== 'confirm_required')
      if (pending.length > 0) {
        const ok = await confirmDialog({
          title: '确认启动 MCP 服务',
          message: pending.map((item) => item.detail || item.server).join('\n\n'),
          okText: '确认启动',
        })
        if (ok) {
          const retry = await connectAllMcpServers(true)
          if (retry.ok) {
            const done = retry.results.filter((item) => item.ok).length
            toast(`已连接 ${done} 个 MCP 服务`, done > 0 ? 'success' : 'info')
            const stillFailed = retry.results.filter((item) => !item.ok)
            if (stillFailed.length > 0) {
              setError(stillFailed.map((item) => `${item.server}: ${item.error || item.status || '失败'}`).join('；'))
            }
          }
        }
      } else {
        const done = r.results.filter((item) => item.ok).length
        toast(`已连接 ${done} 个 MCP 服务`, done > 0 ? 'success' : 'info')
      }
      if (failed.length > 0) {
        setError(failed.map((item) => `${item.server}: ${item.error || item.status || '失败'}`).join('；'))
      }
    } finally {
      setBusyId('')
      await load(false)
    }
  }

  const removeDraft = async (key: string, label: string) => {
    const ok = await confirmDialog({
      title: '删除 MCP 服务',
      message: `删除「${label || '该服务'}」？点「保存」后生效，已连接的会被断开。`,
      danger: true,
      okText: '删除',
    })
    if (!ok) return
    setDrafts((prev) => prev.filter((d) => d.key !== key))
  }

  const statusOf = (rawId: string) => {
    const id = rawId.trim()
    if (!id) return undefined
    return servers.find((s) => s.server === id)
  }

  return (
    <div className="st-section">
      <h5>MCP 服务</h5>
      <div className="st-muted">
        为模型接入 MCP 服务。stdio 走本地子进程，可执行文件限 npx / npm / node / uvx / uv / python / python3 / py，
        参数每行一个，环境变量每行 KEY=VALUE（留空或显示为掩码时沿用已保存的值）；
        http 填服务地址，自动适配 Streamable HTTP（/stream）与旧版 SSE（/sse），
        地址留空或连不上时自动发现本机端点。
      </div>
      <div className="skills-toolbar">
        <button type="button" onClick={() => setDrafts((prev) => [...prev, emptyDraft()])}>新建服务</button>
        <button type="button" onClick={() => void doConnectAll()} disabled={busyId === CONNECT_ALL_KEY}>
          {busyId === CONNECT_ALL_KEY ? '连接中…' : '全部连接'}
        </button>
        <button type="button" onClick={() => void load(false)} disabled={loading}>刷新状态</button>
      </div>
      {error && <div className="db-test-err">{error}</div>}
      {notice && <div className="db-test-ok">{notice}</div>}
      {drafts.length === 0 && !loading && <div className="st-muted">暂无 MCP 服务，点「新建服务」添加。</div>}
      {drafts.map((draft) => {
        const status = statusOf(draft.id)
        const title = draft.label || draft.id || '新服务'
        const draftId = draft.id.trim()
        const busy = draftId !== '' && busyId === draftId
        return (
          <div key={draft.key} className="provider-card">
            <div className="provider-card-head">
              <input
                className="provider-name-field"
                type="text"
                value={draft.label}
                placeholder="服务名称"
                aria-label={`服务名称 ${title}`}
                autoComplete="off"
                onChange={(e) => patchDraft(draft.key, { label: e.target.value })}
              />
              <span className={`provider-badge${status?.connected ? ' provider-badge-user' : ''}`}>
                {status?.connected ? `已连接${status.pid ? `（pid ${status.pid}）` : ''}` : '未连接'}
              </span>
              <div className="provider-action">
                <button
                  type="button"
                  className="provider-action-btn"
                  aria-label={`${status?.connected ? '断开' : '连接'}服务 ${title}`}
                  disabled={busy}
                  onClick={() => (status?.connected ? void doDisconnect(draftId) : void doConnect(draftId))}
                >
                  {busy ? '处理中…' : status?.connected ? '断开' : '连接'}
                </button>
              </div>
              <button
                type="button"
                className="provider-remove"
                aria-label={`删除服务 ${title}`}
                onClick={() => void removeDraft(draft.key, title)}
              >
                删除
              </button>
            </div>
            <div className="provider-fields">
              <div className="st-row">
                <label>服务 ID</label>
                <input
                  type="text"
                  value={draft.id}
                  disabled={!draft.isNew}
                  placeholder="字母数字下划线连字符"
                  aria-label={`服务 ID ${title}`}
                  autoComplete="off"
                  onChange={(e) => patchDraft(draft.key, { id: e.target.value })}
                />
              </div>
              <div className="st-row">
                <label>传输方式</label>
                <select
                  value={draft.transport}
                  aria-label={`传输方式 ${title}`}
                  onChange={(e) => patchDraft(draft.key, {
                    transport: e.target.value === 'http' ? 'http' : 'stdio',
                  })}
                >
                  <option value="stdio">stdio（本地子进程）</option>
                  <option value="http">http（Streamable HTTP / SSE）</option>
                </select>
              </div>
              {draft.transport === 'http' ? (
                <div className="st-row">
                  <label>服务地址</label>
                  <input
                    type="text"
                    value={draft.url}
                    placeholder="http://127.0.0.1:64342/stream 或 /sse"
                    aria-label={`服务地址 ${title}`}
                    autoComplete="off"
                    onChange={(e) => patchDraft(draft.key, { url: e.target.value })}
                  />
                  <button
                    type="button"
                    disabled={discovering === draft.key}
                    onClick={() => void doDiscover(draft.key)}
                  >
                    {discovering === draft.key ? '探测中…' : '探测本机'}
                  </button>
                </div>
              ) : (
                <>
                  <div className="st-row">
                    <label>可执行文件</label>
                    <input
                      type="text"
                      value={draft.executable}
                      list="mcp-executable-options"
                      placeholder="npx"
                      aria-label={`可执行文件 ${title}`}
                      autoComplete="off"
                      onChange={(e) => patchDraft(draft.key, { executable: e.target.value })}
                    />
                  </div>
                  <div className="st-row">
                    <label>参数</label>
                    <textarea
                      rows={3}
                      value={draft.argsText}
                      placeholder={'-y\n@playwright/mcp@latest'}
                      aria-label={`参数 ${title}`}
                      onChange={(e) => patchDraft(draft.key, { argsText: e.target.value })}
                    />
                  </div>
                  <div className="st-row">
                    <label>环境变量</label>
                    <textarea
                      rows={3}
                      value={draft.envText}
                      placeholder="GH_TOKEN="
                      aria-label={`环境变量 ${title}`}
                      onChange={(e) => patchDraft(draft.key, { envText: e.target.value })}
                    />
                  </div>
                </>
              )}
              <div className="st-row">
                <label>调用超时（秒）</label>
                <input
                  type="number"
                  min={1}
                  max={600}
                  value={draft.callTimeout}
                  aria-label={`调用超时 ${title}`}
                  onChange={(e) => patchDraft(draft.key, { callTimeout: e.target.value })}
                />
              </div>
            </div>
            {status && status.tools.length > 0 && (
              <div className="skill-triggers">
                {status.tools.map((tool) => <span key={tool} className="skill-trigger">{tool}</span>)}
              </div>
            )}
            {status && status.transport === 'http' && status.resolved_url
              && status.resolved_url !== status.url && (
              <div className="st-muted">实际连接地址：{status.resolved_url}</div>
            )}
            {status?.last_error && <div className="db-test-err">{status.last_error}</div>}
            {status && status.stderr_tail.length > 0 && (
              <details className="mcp-stderr-wrap">
                <summary>stderr（最近 {status.stderr_tail.length} 行）</summary>
                <pre className="mcp-stderr">{status.stderr_tail.join('\n')}</pre>
              </details>
            )}
          </div>
        )
      })}
      <datalist id="mcp-executable-options">
        {EXECUTABLES.map((name) => <option key={name} value={name} />)}
      </datalist>
    </div>
  )
})
