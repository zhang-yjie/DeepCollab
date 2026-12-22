                                                                                        
                                             
            
                                                           
                                                    
                                                 
                                       
                                                                    
import { useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { apiFetch, deleteSkill, fetchSkills, reloadSkills, setSkillState, testDatabaseConnection, type SkillItem } from '../api'
import {
  applyThemePref,
  fetchConfig,
  fetchConfigDefaults,
  fetchKnowledgeStatus,
  fetchPersonas,
  fetchProjectMemory,
  reindexKnowledge,
  saveConfig,
  savePersonas,
  sessionStore,
  setScenes,
  syncRoleDots,
  syncRoleEfforts,
  syncRoleMeta,
  syncRoleModels,
  syncRoleNames,
  useActiveProjectId,
  useProjects,
  useTheme,
  type ConfigPayload,
  type DbConnectionConfig,
  type ImageGenConfig,
  type VideoGenConfig,
  type KnowledgeStatus,
  type PersonaMap,
  type ThemePref,
} from '../store/session'
import { confirmDialog, toast } from '../store/dialog'
import { ROLE_COLOR, ROLE_LABEL } from '../store/subtasks'
import { ALL_ROLES, DEFAULT_ROLE_DOT_CHAR } from '../lib/roles'
import { availableEfforts } from '../store/effortPolicy'
import { EffortSlider } from './EffortSlider'
import { McpPanel, type McpPanelHandle } from './McpPanel'
import type { RoleKey } from '../types'
import type { ElectronAPI, ShotShortcutInfo } from '../electron'
import { eventToAccelerator } from '../lib/shortcutRecorder'
import { enqueueSave } from '../lib/saveQueue'

                                                 
interface ModelPricing { input: number; output: number; cached_input?: number }
interface ProviderModel { name: string; label?: string; capabilities?: Record<string, boolean>; context_window?: number; reasoning?: { key: string; options: string[]; default: string }; pricing?: ModelPricing; thinking_map?: Record<string, Record<string, unknown>> }
const stripVisionCaps = (caps?: Record<string, boolean>): Record<string, boolean> => {
  const out = { ...(caps ?? {}) }
  delete out.vision
  return out
}
const stripProviderVisionMarks = (providers: ProviderItem[]): ProviderItem[] =>
  providers.map((p) => ({
    ...p,
    models: (p.models ?? []).map((m) =>
      m.capabilities && 'vision' in m.capabilities ? { ...m, capabilities: stripVisionCaps(m.capabilities) } : m,
    ),
  }))
const parseThinkingMapInput = (raw: string): { map?: Record<string, Record<string, unknown>>; error?: string } => {
  const s = raw.trim()
  if (!s) return {}
  let parsed: unknown
  try {
    parsed = JSON.parse(s)
  } catch {
    return { error: '思考档位映射不是合法 JSON' }
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return { error: '思考档位映射需为 JSON 对象（键=档位）' }
  for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
    if (!v || typeof v !== 'object' || Array.isArray(v)) return { error: `档位 ${k} 的值需为 JSON 对象` }
  }
  return { map: parsed as Record<string, Record<string, unknown>> }
}
interface ProviderItem {
  id: string
  name?: string
  builtin?: boolean
  base_url?: string
  api_key?: string
  api_format?: string
  models?: ProviderModel[]
}
interface RoleItem { provider_id?: string; model?: string; reasoning_effort?: string; name?: string; dot?: string; multimodal?: boolean; chinese_think?: boolean }

                                                               
                                                  
const BUILTIN_ENDPOINTS: Record<string, Record<string, string>> = {
  deepseek: {
    chat_completions: 'https://api.deepseek.com/v1',
    responses: 'https://api.deepseek.com',
  },
  'opencode-go': {
    chat_completions: 'https://opencode.ai/zen/go/v1',
    responses: 'https://opencode.ai/zen/go',
  },
  'opencode-zen': {
    chat_completions: 'https://opencode.ai/zen/v1',
    responses: 'https://opencode.ai/zen',
  },
}

                                                         
                                  
const OPENCODE_IDS = ['opencode-go', 'opencode-zen']
const isOpenCode = (id: string) => OPENCODE_IDS.includes(id)

                                                  
                                        
const providerTestModel = (p: ProviderItem, mainModel: string) =>
  String((p.models ?? [])[0]?.name ?? '') || mainModel
function ProviderTestButton({ p, model }: { p: ProviderItem; model: string }) {
  const [state, setState] = useState<{ phase: 'idle' | 'testing' | 'ok' | 'err'; msg?: string }>({ phase: 'idle' })
  const run = async () => {
    if (state.phase === 'testing') return
    setState({ phase: 'testing' })
    try {
      const r = await apiFetch('/api/providers/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: p.id, base_url: p.base_url, api_key: p.api_key, model }),
      })
      const data = (await r.json()) as { ok: boolean; error?: string }
      setState(data.ok ? { phase: 'ok' } : { phase: 'err', msg: String(data.error ?? '连接失败') })
    } catch {
      setState({ phase: 'err', msg: '请求失败' })
    }
  }
  return (
    <div className="provider-action">
      <button
        className={`provider-action-btn${state.phase === 'ok' ? ' provider-action-btn-ok' : state.phase === 'err' ? ' provider-action-btn-err' : ''}`}
        onClick={run}
        disabled={state.phase === 'testing'}
      >
        {state.phase === 'testing' ? '测试中…' : state.phase === 'ok' ? '✓ 连接成功' : state.phase === 'err' ? '✗ 连接失败' : '测试连接'}
      </button>
      {state.phase === 'err' && state.msg && <span className="provider-test-msg">{state.msg}</span>}
    </div>
  )
}

                                                  
                                                    
function SyncModelsButton({ p, onSynced, modelsUrl }: { p: ProviderItem; onSynced: (models: ProviderModel[]) => void; modelsUrl?: string }) {
  const [state, setState] = useState<{ phase: 'idle' | 'syncing' | 'ok' | 'err'; msg?: string }>({ phase: 'idle' })
  const run = async () => {
    if (state.phase === 'syncing') return
    setState({ phase: 'syncing' })
    try {
      const r = await apiFetch('/api/providers/sync-models', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          api_key: p.api_key,
          base_url: p.base_url,
          models_url: modelsUrl,
          provider_id: p.id,
          free_only: p.id === 'opencode-zen',
        }),
      })
      const data = (await r.json()) as { ok: boolean; models?: ProviderModel[]; error?: string }
      if (data.ok && data.models) {
        onSynced(data.models)
        setState({ phase: 'ok' })
      } else {
        setState({ phase: 'err', msg: String(data.error ?? '同步失败') })
      }
    } catch {
      setState({ phase: 'err', msg: '请求失败' })
    }
  }
  return (
    <div className="provider-action">
      <button
        className={`provider-action-btn${state.phase === 'ok' ? ' provider-action-btn-ok' : state.phase === 'err' ? ' provider-action-btn-err' : ''}`}
        onClick={run}
        disabled={state.phase === 'syncing'}
        title={
          p.id === 'opencode-zen'
            ? '同步免费套餐模型列表'
            : p.id === 'deepseek'
              ? '从 DeepSeek 官方 /models 同步模型列表'
              : '同步付费套餐模型列表'
        }
      >
        {state.phase === 'syncing' ? '同步中…' : state.phase === 'ok' ? '✓ 同步成功' : state.phase === 'err' ? '✗ 同步失败' : '同步模型'}
      </button>
      {state.phase === 'err' && state.msg && <span className="provider-test-msg">{state.msg}</span>}
    </div>
  )
}

                                                          
const EMPTY_IMAGE_GEN: ImageGenConfig = {
  source: 'custom',
  provider_id: '',
  base_url: '',
  api_key: '',
  model: '',
  mode: 'sync',
  size: '1280x1280',
  quality: '',
  watermark: null,
  async: { poll_interval_s: 2, timeout_s: 180 },
}

const IMAGE_GEN_SIZES = ['1280x1280', '1568x1056', '1056x1568', '1472x1088', '1088x1472', '1728x960', '960x1728']

function ImageGenSection({
  value,
  providers,
  onChange,
}: {
  value: ImageGenConfig
  providers: ProviderItem[]
  onChange: (patch: Partial<ImageGenConfig>) => void
}) {
  const [test, setTest] = useState<{ phase: 'idle' | 'testing' | 'ok' | 'err'; msg?: string }>({ phase: 'idle' })
  const mode = value.mode === 'async' ? 'async' : 'sync'

  const pickProvider = (pid: string) => {
    if (!pid) {
      onChange({ provider_id: '' })
      return
    }
    const p = providers.find((x) => x.id === pid)
    const raw = (p as unknown as { image_gen?: { model?: string } | string } | undefined)?.image_gen
    const provModel = typeof raw === 'string' ? raw : String(raw?.model ?? '')
    const genModel = (p?.models ?? []).find((m) => m.capabilities?.image_gen)
    onChange({
      provider_id: pid,
      base_url: String(p?.base_url ?? value.base_url ?? ''),
      model: provModel || String(genModel?.name ?? '') || value.model,
    })
  }

  const runTest = async () => {
    const ok = await confirmDialog({
      title: '测试生图连接',
      message: '将真实发起一次生图请求，按供应商计费（智谱约 0.1 元/次）。继续？',
      okText: '继续测试',
    })
    if (!ok) return
    setTest({ phase: 'testing' })
    try {
      const r = await apiFetch('/api/image-gen/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider_id: value.provider_id,
          base_url: value.base_url,
          api_key: value.api_key,
          model: value.model,
          mode,
        }),
      })
      const d = (await r.json()) as { ok: boolean; error?: string; task_id?: string }
      setTest(
        d.ok
          ? { phase: 'ok', msg: d.task_id ? `异步任务已提交：${d.task_id}` : '同步生图成功' }
          : { phase: 'err', msg: String(d.error ?? '测试失败') },
      )
    } catch {
      setTest({ phase: 'err', msg: '请求失败' })
    }
  }

  return (
    <div className="st-section mm-section">
      <h5>
        生图模型
        <span className="st-muted">image_generate 工具使用，与对话模型独立</span>
      </h5>
      <div className="provider-fields">
        <div className="st-row">
          <label htmlFor="mm-image-provider">供应商</label>
          <select id="mm-image-provider" value={value.provider_id ?? ''} onChange={(e) => pickProvider(e.target.value)}>
            <option value="">自定义（手动填地址与密钥）</option>
            {providers.map((p) => (
              <option key={p.id} value={p.id}>{p.name || p.id}</option>
            ))}
          </select>
        </div>
        <div className="st-row">
          <label htmlFor="mm-image-base-url">API 地址</label>
          <input
            id="mm-image-base-url"
            type="text"
            value={value.base_url ?? ''}
            placeholder="https://open.bigmodel.cn/api/paas/v4"
            onChange={(e) => onChange({ base_url: e.target.value })}
          />
        </div>
        <div className="st-row">
          <label htmlFor="mm-image-api-key">API Key</label>
          <input
            id="mm-image-api-key"
            type="password"
            autoComplete="off"
            value={value.api_key ?? ''}
            placeholder="留空则复用所选供应商的 Key"
            onChange={(e) => onChange({ api_key: e.target.value })}
          />
        </div>
        <div className="st-grid2">
          <div className="st-row">
            <label htmlFor="mm-image-model">模型</label>
            <input
              id="mm-image-model"
              type="text"
              value={value.model ?? ''}
              placeholder="glm-image"
              onChange={(e) => onChange({ model: e.target.value })}
            />
          </div>
          <div className="st-row">
            <label htmlFor="mm-image-size">默认尺寸</label>
            <input
              id="mm-image-size"
              type="text"
              list="image-gen-size-list"
              value={value.size ?? ''}
              placeholder="1280x1280"
              onChange={(e) => onChange({ size: e.target.value })}
            />
            <datalist id="image-gen-size-list">
              {IMAGE_GEN_SIZES.map((s) => <option key={s} value={s} />)}
            </datalist>
          </div>
        </div>
        <div className="st-grid2">
          <div className="st-row">
            <label htmlFor="mm-image-quality">画质</label>
            <select id="mm-image-quality" value={value.quality ?? ''} onChange={(e) => onChange({ quality: e.target.value })}>
              <option value="">默认</option>
              <option value="hd">hd</option>
              <option value="standard">standard</option>
            </select>
          </div>
          <div className="st-row">
            <label htmlFor="mm-image-watermark">水印</label>
            <select
              id="mm-image-watermark"
              value={value.watermark === true ? 'on' : value.watermark === false ? 'off' : 'default'}
              onChange={(e) => onChange({ watermark: e.target.value === 'default' ? null : e.target.value === 'on' })}
            >
              <option value="default">默认</option>
              <option value="on">加水印</option>
              <option value="off">去水印（智谱需先签声明）</option>
            </select>
          </div>
        </div>
        <div className="st-row">
          <span className="mm-label">调用方式</span>
          <div className="mm-seg" role="group" aria-label="调用方式">
            <button type="button" className={mode === 'sync' ? 'active' : ''} onClick={() => onChange({ mode: 'sync' })}>同步</button>
            <button type="button" className={mode === 'async' ? 'active' : ''} onClick={() => onChange({ mode: 'async' })}>异步</button>
          </div>
        </div>
        {mode === 'async' && (
          <div className="st-grid2">
            <div className="st-row">
              <label htmlFor="mm-image-poll">轮询（秒）</label>
              <input
                id="mm-image-poll"
                type="number"
                min={0}
                step={1}
                value={value.async?.poll_interval_s ?? 2}
                onChange={(e) => onChange({ async: { ...value.async, poll_interval_s: Number(e.target.value) } })}
              />
            </div>
            <div className="st-row">
              <label htmlFor="mm-image-timeout">超时（秒）</label>
              <input
                id="mm-image-timeout"
                type="number"
                min={1}
                step={10}
                value={value.async?.timeout_s ?? 180}
                onChange={(e) => onChange({ async: { ...value.async, timeout_s: Number(e.target.value) } })}
              />
            </div>
          </div>
        )}
      </div>
      <div className="mm-foot">
        <span className="mm-hint">
          {mode === 'async'
            ? '仅智谱 glm-image 支持异步，其他供应商请选同步；超时会把任务 ID 回给模型续查'
            : '同步一次请求出图，兼容智谱与火山方舟 Seedream；测试连接会计费'}
        </span>
        <div className="provider-action">
          <button
            type="button"
            className={`provider-action-btn${test.phase === 'ok' ? ' provider-action-btn-ok' : test.phase === 'err' ? ' provider-action-btn-err' : ''}`}
            onClick={() => void runTest()}
            disabled={test.phase === 'testing'}
          >
            {test.phase === 'testing' ? '测试中…' : test.phase === 'ok' ? '✓ 连接成功' : test.phase === 'err' ? '✗ 连接失败' : '测试连接'}
          </button>
          {test.msg && <span className="provider-test-msg" title={test.msg}>{test.msg}</span>}
        </div>
      </div>
    </div>
  )
}

const EMPTY_VIDEO_GEN: VideoGenConfig = {
  protocol: 'zhipu',
  provider_id: '',
  base_url: '',
  api_key: '',
  model: '',
  size: '1920x1080',
  duration: 5,
  fps: 30,
  with_audio: false,
  quality: '',
  async: { poll_interval_s: 5, timeout_s: 600 },
}

const VIDEO_GEN_SIZES = ['1280x720', '720x1280', '1024x1024', '1920x1080', '1080x1920', '2048x1080', '3840x2160']

function klingDurationRange(model: string): { min: number; max: number; step: number } {
  const m = String(model ?? '').toLowerCase()
  if (m.includes('4.5')) return { min: 3, max: 45, step: 1 }
  if (m.includes('4.0-flash') || m.includes('4-0-flash')) return { min: 3, max: 20, step: 1 }
  if (m.includes('4.0') || m.includes('4-0')) return { min: 3, max: 30, step: 1 }
  if (m.includes('3.0') || m.includes('3-0') || m.includes('v3')) return { min: 3, max: 15, step: 1 }
  if (m.includes('o1')) return { min: 3, max: 10, step: 1 }
  return { min: 5, max: 10, step: 5 }
}

const VIDEO_PROTOCOLS = [
  {
    id: 'zhipu',
    label: '智谱 CogVideoX',
    base: 'https://open.bigmodel.cn/api/paas/v4',
    model: 'cogvideox-3',
    hint: '智谱异步任务：提交后轮询，超时会把手上的 task_id 回给模型续查；出片通常 1-5 分钟，测试连接会计费',
  },
  {
    id: 'ark',
    label: '火山方舟 Seedance（即梦）',
    base: 'https://ark.cn-beijing.volces.com/api/v3',
    model: 'doubao-seedance-1-0-pro-250528',
    hint: '方舟按 content 多模态数组提交，分辨率与比例由默认分辨率换算；模型填方舟控制台的 Model ID 或推理接入点',
  },
  {
    id: 'kling',
    label: '可灵 Kling',
    base: 'https://api-beijing.klingai.com',
    model: 'kling-2.6',
    hint: '可灵用 API Key 鉴权，模型写在接口路径里（如 kling-2.6 / kling-4.0 / kling-4.5-preview）；首尾帧仅支持 1080p，测试连接会计费',
  },
]

function VideoGenSection({
  value,
  providers,
  onChange,
}: {
  value: VideoGenConfig
  providers: ProviderItem[]
  onChange: (patch: Partial<VideoGenConfig>) => void
}) {
  const [test, setTest] = useState<{ phase: 'idle' | 'testing' | 'ok' | 'err'; msg?: string }>({ phase: 'idle' })
  const protocol = String(value.protocol || 'zhipu')
  const meta = VIDEO_PROTOCOLS.find((p) => p.id === protocol) ?? VIDEO_PROTOCOLS[0]
  const isKling = protocol === 'kling'
  const usesFps = protocol === 'zhipu'
  const usesQuality = protocol === 'zhipu'

  const pickProtocol = (id: string) => {
    const next = VIDEO_PROTOCOLS.find((p) => p.id === id)
    const patch: Partial<VideoGenConfig> = { protocol: id }
    if (next) {
      if (!value.base_url || value.base_url === meta.base) patch.base_url = next.base
      if (!value.model || value.model === meta.model) patch.model = next.model
    }
    onChange(patch)
  }

  const pickProvider = (pid: string) => {
    if (!pid) {
      onChange({ provider_id: '' })
      return
    }
    const p = providers.find((x) => x.id === pid)
    const raw = (p as unknown as { video_gen?: { model?: string } | string } | undefined)?.video_gen
    const provModel = typeof raw === 'string' ? raw : String(raw?.model ?? '')
    const genModel = (p?.models ?? []).find((m) => m.capabilities?.video_gen)
    onChange({
      provider_id: pid,
      base_url: String(p?.base_url ?? value.base_url ?? ''),
      model: provModel || String(genModel?.name ?? '') || value.model,
    })
  }

  const runTest = async () => {
    const ok = await confirmDialog({
      title: '测试视频生成',
      message: '将真实提交一次 5 秒视频任务（按供应商计费），只提交不等待出片。继续？',
      okText: '继续测试',
    })
    if (!ok) return
    setTest({ phase: 'testing' })
    try {
      const r = await apiFetch('/api/video-gen/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          protocol,
          provider_id: value.provider_id,
          base_url: value.base_url,
          api_key: value.api_key,
          model: value.model,
          size: value.size,
          duration: value.duration,
          fps: value.fps,
          with_audio: value.with_audio,
          quality: value.quality,
        }),
      })
      const d = (await r.json()) as { ok: boolean; error?: string; task_id?: string }
      setTest(
        d.ok
          ? { phase: 'ok', msg: d.task_id ? `任务已提交：${d.task_id}` : '提交成功' }
          : { phase: 'err', msg: String(d.error ?? '测试失败') },
      )
    } catch {
      setTest({ phase: 'err', msg: '请求失败' })
    }
  }

  const klingDur = klingDurationRange(value.model)
  const durationField = isKling ? (
    <div className="st-row">
      <label htmlFor="mm-video-duration">时长（秒）</label>
      <input
        id="mm-video-duration"
        type="number"
        min={klingDur.min}
        max={klingDur.max}
        step={klingDur.step}
        value={value.duration ?? 5}
        onChange={(e) => onChange({ duration: Number(e.target.value) || 5 })}
      />
    </div>
  ) : (
    <div className="st-row">
      <label htmlFor="mm-video-duration">时长</label>
      <select
        id="mm-video-duration"
        value={value.duration === 10 ? '10' : '5'}
        onChange={(e) => onChange({ duration: Number(e.target.value) })}
      >
        <option value="5">5 秒</option>
        <option value="10">10 秒</option>
      </select>
    </div>
  )

  return (
    <div className="st-section mm-section">
      <h5>
        视频生成
        <span className="st-muted">video_generate 工具使用，与对话模型独立</span>
      </h5>
      <div className="provider-fields">
        <div className="st-row">
          <label htmlFor="mm-video-protocol">接口协议</label>
          <select id="mm-video-protocol" value={protocol} onChange={(e) => pickProtocol(e.target.value)}>
            {VIDEO_PROTOCOLS.map((p) => (
              <option key={p.id} value={p.id}>{p.label}</option>
            ))}
          </select>
        </div>
        {!isKling && (
          <div className="st-row">
            <label htmlFor="mm-video-provider">供应商</label>
            <select id="mm-video-provider" value={value.provider_id ?? ''} onChange={(e) => pickProvider(e.target.value)}>
              <option value="">自定义（手动填地址与密钥）</option>
              {providers.map((p) => (
                <option key={p.id} value={p.id}>{p.name || p.id}</option>
              ))}
            </select>
          </div>
        )}
        <div className="st-row">
          <label htmlFor="mm-video-base-url">API 地址</label>
          <input
            id="mm-video-base-url"
            type="text"
            value={value.base_url ?? ''}
            placeholder={meta.base}
            onChange={(e) => onChange({ base_url: e.target.value })}
          />
        </div>
        <div className="st-row">
          <label htmlFor="mm-video-api-key">API Key</label>
          <input
            id="mm-video-api-key"
            type="password"
            autoComplete="off"
            value={value.api_key ?? ''}
            placeholder={
              protocol === 'ark'
                ? '方舟 API Key'
                : protocol === 'kling'
                  ? '可灵控制台 API Key'
                  : '留空则复用所选供应商的 Key'
            }
            onChange={(e) => onChange({ api_key: e.target.value })}
          />
        </div>
        <div className="st-grid2">
          <div className="st-row">
            <label htmlFor="mm-video-model">模型</label>
            <input
              id="mm-video-model"
              type="text"
              value={value.model ?? ''}
              placeholder={meta.model}
              onChange={(e) => onChange({ model: e.target.value })}
            />
          </div>
          <div className="st-row">
            <label htmlFor="mm-video-size">默认分辨率</label>
            <input
              id="mm-video-size"
              type="text"
              list="video-gen-size-list"
              value={value.size ?? ''}
              placeholder="1920x1080"
              onChange={(e) => onChange({ size: e.target.value })}
            />
            <datalist id="video-gen-size-list">
              {VIDEO_GEN_SIZES.map((s) => <option key={s} value={s} />)}
            </datalist>
          </div>
        </div>
        {usesFps ? (
          <div className="st-grid2">
            {durationField}
            <div className="st-row">
              <label htmlFor="mm-video-fps">帧率</label>
              <select
                id="mm-video-fps"
                value={value.fps === 60 ? '60' : '30'}
                onChange={(e) => onChange({ fps: Number(e.target.value) })}
              >
                <option value="30">30 fps</option>
                <option value="60">60 fps</option>
              </select>
            </div>
          </div>
        ) : (
          durationField
        )}
        <div className={usesQuality ? 'st-grid2' : undefined}>
          {usesQuality && (
            <div className="st-row">
              <label htmlFor="mm-video-quality">画质</label>
              <select id="mm-video-quality" value={value.quality ?? ''} onChange={(e) => onChange({ quality: e.target.value })}>
                <option value="">默认</option>
                <option value="quality">质量优先</option>
                <option value="speed">速度优先</option>
              </select>
            </div>
          )}
          <div className="st-row">
            <label htmlFor="mm-video-audio">音效</label>
            <select
              id="mm-video-audio"
              value={value.with_audio ? 'on' : 'off'}
              onChange={(e) => onChange({ with_audio: e.target.value === 'on' })}
            >
              <option value="off">不生成</option>
              <option value="on">生成 AI 音效</option>
            </select>
          </div>
        </div>
        <div className="st-row">
          <span className="mm-label">轮询 / 超时（秒）</span>
          <div className="mm-pair-input">
            <input
              id="mm-video-poll"
              type="number"
              min={0}
              step={1}
              aria-label="轮询间隔（秒）"
              value={value.async?.poll_interval_s ?? 5}
              onChange={(e) => onChange({ async: { ...value.async, poll_interval_s: Number(e.target.value) } })}
            />
            <input
              id="mm-video-timeout"
              type="number"
              min={1}
              step={30}
              aria-label="超时（秒）"
              value={value.async?.timeout_s ?? 600}
              onChange={(e) => onChange({ async: { ...value.async, timeout_s: Number(e.target.value) } })}
            />
          </div>
        </div>
      </div>
      <div className="mm-foot">
        <span className="mm-hint">{meta.hint}</span>
        <div className="provider-action">
          <button
            type="button"
            className={`provider-action-btn${test.phase === 'ok' ? ' provider-action-btn-ok' : test.phase === 'err' ? ' provider-action-btn-err' : ''}`}
            onClick={() => void runTest()}
            disabled={test.phase === 'testing'}
          >
            {test.phase === 'testing' ? '提交中…' : test.phase === 'ok' ? '✓ 提交成功' : test.phase === 'err' ? '✗ 提交失败' : '测试连接'}
          </button>
          {test.msg && <span className="provider-test-msg" title={test.msg}>{test.msg}</span>}
        </div>
      </div>
    </div>
  )
}

// ── 截图快捷键（Electron 桌面端）：录制式自定义改键 + 冲突状态展示 ──
function ScreenshotShortcutSection() {
  const [info, setInfo] = useState<ShotShortcutInfo | null>(null)
  const [recording, setRecording] = useState(false)
  const [busy, setBusy] = useState(false)
  const [hint, setHint] = useState('')

  useEffect(() => {
    const api = (window as unknown as { electronAPI?: ElectronAPI }).electronAPI
    if (!api?.getScreenshotShortcutInfo) return
    void api.getScreenshotShortcutInfo().then(setInfo).catch(() => undefined)
    const unsub = api.onScreenshotShortcutChanged?.((i) => setInfo(i))
    return () => unsub?.()
  }, [])

  const applyShortcut = async (acc: string | null) => {
    const api = (window as unknown as { electronAPI?: ElectronAPI }).electronAPI
    if (!api?.setScreenshotShortcut) return
    setBusy(true)
    try {
      const r = await api.setScreenshotShortcut(acc)
      setInfo(r)
      if (!r.ok) {
        // 注册失败（被占用/格式无效）：保持录制态，方便立刻换一个组合
        setHint(`${r.error ?? '设置失败'}，换一个组合或按 Esc 取消`)
        return
      }
      toast(acc ? `截图快捷键已设为 ${r.active}` : '已恢复默认截图快捷键', 'success')
      setRecording(false)
      setHint('')
    } catch {
      toast('设置失败', 'error')
      setRecording(false)
      setHint('')
    } finally {
      setBusy(false)
    }
  }

  const onRecordKeyDown = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    e.preventDefault()
    e.stopPropagation()
    if (e.key === 'Escape') {
      setRecording(false)
      setHint('')
      return
    }
    const acc = eventToAccelerator(e.nativeEvent)
    if (!acc) {
      setHint('需包含 Ctrl/Alt/Shift 至少一个修饰键（F1-F24 可单独使用）')
      return
    }
    void applyShortcut(acc)
  }

  const statusText = !info
    ? '当前生效：（仅桌面端可用）'
    : info.source === 'custom'
      ? `当前生效：${info.active}（自定义）`
      : info.source === 'default'
        ? '当前生效：Ctrl+Alt+A（默认）'
        : info.source === 'fallback'
          ? `当前生效：${info.active}（${info.fallbackFrom} 已被其他应用占用，自动降级）`
          : info.source === 'fallback-custom'
            ? `当前生效：${info.active}（自定义 ${info.fallbackFrom} 被占用，自动降级）`
            : '当前生效：无全局快捷键'

  return (
    <div className="st-section">
      <h5>截图快捷键</h5>
      <div className="st-row">
        <span className="st-muted">{statusText}</span>
      </div>
      <div className="st-row">
        {recording ? (
          <input
            autoFocus
            readOnly
            value={hint || '按下新组合键…（Esc 取消）'}
            onKeyDown={onRecordKeyDown}
            onBlur={() => { setRecording(false); setHint('') }}
            style={{ minWidth: 280 }}
          />
        ) : (
          <button type="button" disabled={busy} onClick={() => setRecording(true)}>自定义快捷键</button>
        )}
        <button type="button" disabled={busy} onClick={() => void applyShortcut(null)}>恢复默认</button>
      </div>
      <span className="st-muted">
        默认 Ctrl+Alt+A（QQ 同款，先到先得），被占用时自动退 Ctrl+Shift+S；自定义键持久保存，下次启动优先生效。
      </span>
    </div>
  )
}

export function SettingsPanel({ onClose }: { onClose: () => void }) {
  const [cfg, setCfg] = useState<ConfigPayload | null>(null)
                                                   
                                           
  const [loadError, setLoadError] = useState('')
  const [loadAttempt, setLoadAttempt] = useState(0)
  const retryLoad = () => setLoadAttempt((n) => n + 1)
                                                           
  const [newSceneName, setNewSceneName] = useState('')
  const addScene = () => {
    const name = newSceneName.trim()
    if (!name || !cfg) return
    const key = `scene-${Date.now()}`
    setCfg({ ...cfg, scenes: { ...(cfg?.scenes ?? {}), [key]: { name, builtin: false, system_prompt: '' } } })
    setNewSceneName('')
  }
  const patchScene = (key: string, patch: { name?: string; system_prompt?: string }) => {
    const sc = cfg?.scenes?.[key]
    if (!sc || !cfg) return
    setCfg({ ...cfg, scenes: { ...(cfg?.scenes ?? {}), [key]: { ...sc, ...patch } } })
  }
  const removeScene = async (key: string) => {
    if (!cfg) return
    const sc = cfg.scenes?.[key]
    if (!sc) return
    const ok = await confirmDialog({
      title: '删除自定义场景',
      message: `删除场景「${sc.name}」？删除后不可恢复。`,
      danger: true,
      okText: '删除',
    })
    if (!ok) return
    const scenes = { ...(cfg?.scenes ?? {}) }
    delete scenes[key]
    setCfg({ ...cfg, scenes })
  }
  const [saving, setSaving] = useState(false)
  const [status, setStatus] = useState<{ text: string; cls: string }>({ text: '', cls: '' })
                                  
  const [showKeys, setShowKeys] = useState(false)
                                                  
  const [tab, setTab] = useState<'config' | 'access' | 'scenes' | 'skills' | 'database' | 'mcp' | 'multimodal'>('config')
  const mcpRef = useRef<McpPanelHandle>(null)
  const [mcpMounted, setMcpMounted] = useState(false)
  useEffect(() => {
    if (tab === 'mcp') setMcpMounted(true)
  }, [tab])
                                                    
                                      
  const [projMem, setProjMem] = useState<{ path: string; exists: boolean; content: string; updated_at: string | null } | null>(null)
                                        
  const [kbStatus, setKbStatus] = useState<KnowledgeStatus | null>(null)
  const [kbBusy, setKbBusy] = useState(false)
                                      
  const activeProjectId = useActiveProjectId()
                                                            
  const projects = useProjects()
  const projWorkspace = projects.find((p) => p.id === activeProjectId)?.workspace ?? ''
                                
  const theme = useTheme()
                                                             
  const [deletedIds, setDeletedIds] = useState<string[]>([])
                                                         
  const [showAddModal, setShowAddModal] = useState(false)
  const [addName, setAddName] = useState('')
  const [addUrl, setAddUrl] = useState('')
  const [addKey, setAddKey] = useState('')
                                                            
  const [showAddModelModal, setShowAddModelModal] = useState(false)
  const [addModelIdx, setAddModelIdx] = useState(-1)
  const [addModelName, setAddModelName] = useState('')
  const [addModelLabel, setAddModelLabel] = useState('')
  const [addModelCtx, setAddModelCtx] = useState('')
                                              
  const [addModelReasonKey, setAddModelReasonKey] = useState('')
  const [addModelReasonOptions, setAddModelReasonOptions] = useState('')
  const [addModelReasonDefault, setAddModelReasonDefault] = useState('')
  const [addModelThinkingMap, setAddModelThinkingMap] = useState('')
  const [editModelMidx, setEditModelMidx] = useState(-1)
  const [sceneDefaults, setSceneDefaults] = useState<Record<string, string> | null>(null)
  const [personas, setPersonas] = useState<PersonaMap>({})
                                               
  const [editingRoleName, setEditingRoleName] = useState<string | null>(null)
  const [editRoleNameValue, setEditRoleNameValue] = useState('')
                          
  const [editingRoleDot, setEditingRoleDot] = useState<string | null>(null)
  const [editRoleDotValue, setEditRoleDotValue] = useState('')
  const [skills, setSkills] = useState<SkillItem[] | null>(null)
  const [skillLoadErrors, setSkillLoadErrors] = useState<SkillItem[]>([])
  const [skillsErr, setSkillsErr] = useState('')
  const [stateFileError, setStateFileError] = useState('')
  const [userSkillsDir, setUserSkillsDir] = useState('')
  const [skillsBusy, setSkillsBusy] = useState(false)
  const [dbDeletedIds, setDbDeletedIds] = useState<string[]>([])
  const [dbTesting, setDbTesting] = useState('')
  const [dbTestResult, setDbTestResult] = useState<Record<string, { ok: boolean; text: string }>>({})

  const dbConns: DbConnectionConfig[] = cfg?.databases?.connections ?? []
  const dbTypes = cfg?.databases?.types ?? []
  const dbPatch = (idx: number, patch: Partial<DbConnectionConfig>) => {
    if (!cfg) return
    const conns = dbConns.map((c, i) => (i === idx ? { ...c, ...patch } : c))
    setCfg({ ...cfg, databases: { ...(cfg.databases ?? { connections: [] }), connections: conns } })
  }
  const dbAdd = () => {
    if (!cfg) return
    const id = `db-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`
    const conn: DbConnectionConfig = {
      id,
      name: '新连接',
      type: 'mysql',
      host: '127.0.0.1',
      port: 3306,
      user: '',
      password: '',
      database: '',
      charset: 'utf8mb4',
      max_rows: cfg.databases?.max_rows ?? 200,
      timeout_s: cfg.databases?.timeout_s ?? 15,
      readonly: true,
      enabled: true,
    }
    setCfg({ ...cfg, databases: { ...(cfg.databases ?? {}), connections: [...dbConns, conn] } })
    setStatus({ text: '已新建连接', cls: '' })
  }
  const dbRemove = async (idx: number) => {
    const conn = dbConns[idx]
    if (!conn || !cfg) return
    const ok = await confirmDialog({
      title: '删除数据库连接',
      message: `删除连接「${conn.name || conn.id}」？保存后配置将被移除。`,
      danger: true,
      okText: '删除',
    })
    if (!ok) return
    if (conn.id && !dbDeletedIds.includes(conn.id)) setDbDeletedIds([...dbDeletedIds, conn.id])
    setCfg({ ...cfg, databases: { ...(cfg.databases ?? {}), connections: dbConns.filter((_, i) => i !== idx) } })
  }
  const dbTest = async (conn: DbConnectionConfig) => {
    setDbTesting(conn.id)
    try {
      const r = await testDatabaseConnection({ ...conn })
      const text = r.ok
        ? `连接成功${r.version ? `（${r.version}）` : ''}${r.database ? `，当前库 ${r.database}` : ''}${typeof r.elapsed_ms === 'number' ? ` ${r.elapsed_ms}ms` : ''}`
        : `连接失败：${r.message || '未知错误'}`
      setDbTestResult((prev) => ({ ...prev, [conn.id]: { ok: r.ok, text } }))
    } finally {
      setDbTesting('')
    }
  }

  const loadSkills = async () => {
    setSkillsBusy(true)
    try {
      const r = await fetchSkills()
      if (!r.ok) {
        setSkillsErr(r.error || '技能清单加载失败')
        return
      }
      setSkillsErr('')
      setSkills(r.skills)
      setSkillLoadErrors(r.load_errors)
      setStateFileError(r.state_file_error || '')
      setUserSkillsDir(r.user_dir || '')
    } finally {
      setSkillsBusy(false)
    }
  }

  useEffect(() => {
    if (tab === 'skills') void loadSkills()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab])

  const reloadSkillsClick = async () => {
    setSkillsBusy(true)
    try {
      const r = await reloadSkills()
      if (!r.ok) {
        setSkillsErr(r.error || '技能重载失败')
        return
      }
      await loadSkills()
    } finally {
      setSkillsBusy(false)
    }
  }

  const toggleSkill = async (s: SkillItem) => {
    setSkillsBusy(true)
    try {
      const r = await setSkillState(s.id, s.disabled)
      if (!r.ok) {
        setSkillsErr(r.error || '操作失败')
        return
      }
      await loadSkills()
    } finally {
      setSkillsBusy(false)
    }
  }

  const removeSkill = async (s: SkillItem) => {
    const ok = await confirmDialog({
      title: '删除用户技能',
      message: `删除技能「${s.name}」（${s.id}）？将删除技能包目录，不可恢复。`,
      danger: true,
      okText: '删除',
    })
    if (!ok) return
    setSkillsBusy(true)
    try {
      const r = await deleteSkill(s.id)
      if (!r.ok) {
        setSkillsErr(r.error || '删除失败')
        return
      }
      await loadSkills()
    } finally {
      setSkillsBusy(false)
    }
  }

  useEffect(() => {
    let alive = true
    setLoadError('')
    fetchConfig().then((c) => {
      if (!alive) return
      if (!c) {
        setLoadError('配置加载失败：后端未就绪或返回异常，请确认后端已启动后重试')
        return
      }
      setCfg(c)
                            
      syncRoleNames((c?.roles ?? {}) as Record<string, unknown>)
      syncRoleDots((c?.roles ?? {}) as Record<string, unknown>)
      syncRoleModels((c?.roles ?? {}) as Record<string, unknown>)
                                            
      syncRoleEfforts((c?.roles ?? {}) as Record<string, unknown>)
      syncRoleMeta(c)
    })
    fetchProjectMemory(activeProjectId || undefined).then((p) => {
      if (!alive) return
      if (p) setProjMem(p)
    })
    fetchKnowledgeStatus().then((k) => {
      if (!alive) return
      setKbStatus(k)
    })
    fetchPersonas().then((p) => {
      if (!alive) return
      if (p) setPersonas(p)
    })
    return () => {
      alive = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeProjectId, loadAttempt])

  if (loadError) {
    return (
      <div className="settings-backdrop" onClick={onClose}>
        <div className="settings-panel settings-load-error" onClick={(e) => e.stopPropagation()}>
          <div className="settings-load-error-box">
            <div className="settings-load-error-msg">{loadError}</div>
            <div className="settings-load-error-actions">
              <button type="button" onClick={retryLoad}>重试</button>
              <button type="button" onClick={onClose}>关闭</button>
            </div>
          </div>
        </div>
      </div>
    )
  }

  if (!cfg) return <div className="settings-backdrop" onClick={onClose}><div className="settings-panel" onClick={(e) => e.stopPropagation()}>加载中…</div></div>

  const setRole = (key: string, patch: Record<string, unknown>) => {
    setCfg({ ...cfg, roles: { ...cfg.roles, [key]: { ...((cfg.roles[key] as Record<string, unknown>) ?? {}), ...patch } } })
  }

  const imageGen: ImageGenConfig = { ...EMPTY_IMAGE_GEN, ...(cfg.image_gen ?? {}), source: 'custom' }
  const patchImageGen = (patch: Partial<ImageGenConfig>) =>
    setCfg({ ...cfg, image_gen: { ...imageGen, ...patch } })

  const videoGen: VideoGenConfig = { ...EMPTY_VIDEO_GEN, ...(cfg.video_gen ?? {}) }
  const patchVideoGen = (patch: Partial<VideoGenConfig>) =>
    setCfg({ ...cfg, video_gen: { ...videoGen, ...patch } })

                                       
                                                                           
  const providers = cfg.providers as unknown as ProviderItem[]
  const roles = cfg.roles as unknown as Record<string, RoleItem>
  const patchProvider = (idx: number, patch: Record<string, unknown>) => {
    const next = providers.map((p, i) => (i === idx ? { ...p, ...patch } : p))
    setCfg({ ...cfg, providers: next as unknown as ConfigPayload['providers'] })
  }
                                                          
  const startEditRoleName = (key: string) => {
    const cur = String(((roles[key] as RoleItem | undefined)?.name ?? '') || (ROLE_LABEL[key as RoleKey] ?? key))
    setEditRoleNameValue(cur)
    setEditingRoleName(key)
  }
  const saveRoleName = (key: string) => {
    const next = editRoleNameValue.trim()
    if (next) {
      const conflict = ALL_ROLES.find((k) => {
        if (k === key) return false
        const cur = String(((roles[k] as RoleItem | undefined)?.name ?? '') || (ROLE_LABEL[k] ?? k)).trim()
        return cur === next
      })
      if (conflict) {
        toast(`角色名「${next}」已被${ROLE_LABEL[conflict] ?? conflict}占用，请换一个（重名会导致 @角色 指向错误）`, 'error')
        return
      }
    }
    const nextRoles = { ...cfg.roles, [key]: { ...((cfg.roles[key] as Record<string, unknown>) ?? {}), name: next } }
    setCfg({ ...cfg, roles: nextRoles })
    syncRoleNames(nextRoles as Record<string, unknown>)
    setEditingRoleName(null)
  }
  const cancelEditRoleName = () => {
    setEditingRoleName(null)
    setEditRoleNameValue('')
  }
                                    
  const startEditRoleDot = (key: string) => {
    const cur = String(((roles[key] as RoleItem | undefined)?.dot ?? '') || DEFAULT_ROLE_DOT_CHAR[key as RoleKey])
    setEditRoleDotValue(cur)
    setEditingRoleDot(key)
  }
  const saveRoleDot = (key: string) => {
                                               
                                 
    const nextRoles = { ...cfg.roles, [key]: { ...((cfg.roles[key] as Record<string, unknown>) ?? {}), dot: editRoleDotValue.trim() } }
    setCfg({ ...cfg, roles: nextRoles })
    syncRoleDots(nextRoles as Record<string, unknown>)
    setEditingRoleDot(null)
  }
  const cancelEditRoleDot = () => {
    setEditingRoleDot(null)
    setEditRoleDotValue('')
  }
  const patchProviderModels = (idx: number, models: ProviderModel[]) => {
    patchProvider(idx, { models })
  }
  const mergeProviderModels = (idx: number, fetched: ProviderModel[]) => {
    const existing = providers[idx]?.models ?? []
    const seen = new Set(existing.map((m) => m.name).filter(Boolean))
    const merged = [
      ...existing,
      ...fetched.filter((m) => m.name && !seen.has(m.name)),
    ]
    patchProvider(idx, { models: merged })
  }
  const addProvider = () => {
                                 
    setAddName('')
    setAddUrl('')
    setAddKey('')
    setShowAddModal(true)
  }
  const confirmAddProvider = () => {
    const url = addUrl.trim()
    if (!url) return
    const pid = `custom-${Date.now().toString(36)}`
    setCfg({
      ...cfg,
      providers: [
        ...providers,
        {
          id: pid,
          name: addName.trim() || '自定义供应商',
          builtin: false,
          base_url: url,
          api_key: addKey.trim(),
          api_format: 'chat_completions',
          models: [],
        },
      ] as unknown as ConfigPayload['providers'],
    })
    setShowAddModal(false)
  }
  const removeProvider = async (idx: number) => {
    const p = providers[idx]
    const ok = await confirmDialog({
      title: '删除供应商',
      message: `删除供应商「${p.name || p.id}」？引用它的角色将回落默认模型。`,
      danger: true,
      okText: '删除',
    })
    if (!ok) return
    setCfg({ ...cfg, providers: providers.filter((_, i) => i !== idx) as unknown as ConfigPayload['providers'] })
    setDeletedIds((d) => [...d, String(p.id)])
  }
const addModel = (idx: number) => {
                                                               
    setEditModelMidx(-1)
    setAddModelIdx(idx)
    setAddModelName('')
    setAddModelLabel('')
    setAddModelCtx('')
    setAddModelReasonKey('')
    setAddModelReasonOptions('')
    setAddModelReasonDefault('')
    setAddModelThinkingMap('')
    setShowAddModelModal(true)
  }
  const startEditModel = (idx: number, midx: number) => {
    const m = providers[idx]?.models?.[midx]
    if (!m) return
    setEditModelMidx(midx)
    setAddModelIdx(idx)
    setAddModelName(m.name ?? '')
    setAddModelLabel(m.label ?? '')
    setAddModelCtx(m.context_window != null ? String(m.context_window) : '')
    setAddModelReasonKey(m.reasoning?.key ?? '')
    setAddModelReasonOptions((m.reasoning?.options ?? []).join(', '))
    setAddModelReasonDefault(m.reasoning?.default ?? '')
    setAddModelThinkingMap(m.thinking_map ? JSON.stringify(m.thinking_map) : '')
    setShowAddModelModal(true)
  }
  const thinkingMapError = parseThinkingMapInput(addModelThinkingMap).error ?? ''
  const mergeModelEntry = (
    old: ProviderModel,
    next: ProviderModel,
    thinkingMap?: Record<string, Record<string, unknown>>,
  ): ProviderModel => {
    const merged: ProviderModel = { ...old, ...next }
    if (thinkingMap) merged.thinking_map = thinkingMap
    else delete merged.thinking_map
    return merged
  }
  const confirmAddModel = () => {
    const name = addModelName.trim()
    if (!name || addModelIdx < 0) return
                                                      
    const rk = addModelReasonKey.trim()
    const ro = addModelReasonOptions.trim()
    const rd = addModelReasonDefault.trim()
    const partial = [rk, ro, rd].filter(Boolean).length !== 0 && [rk, ro, rd].filter(Boolean).length !== 3
    if (partial) return
    const tm = parseThinkingMapInput(addModelThinkingMap)
    if (tm.error) return
    const ctx = parseInt(addModelCtx, 10)
    const model: ProviderModel = {
      name,
      label: addModelLabel.trim() || name,
      ...(Number.isFinite(ctx) && ctx > 0 ? { context_window: ctx } : {}),
      capabilities: {
        ...stripVisionCaps(providers[addModelIdx]?.models?.[editModelMidx]?.capabilities),
      },
      ...(rk && ro && rd
        ? {
            reasoning: {
              key: rk,
              options: ro.split(',').map((s) => s.trim()).filter(Boolean),
              default: rd,
            },
          }
        : {}),
      ...(tm.map ? { thinking_map: tm.map } : {}),
    }
    const oldModels = providers[addModelIdx]?.models ?? []
    if (editModelMidx >= 0) {
      const oldName = oldModels[editModelMidx]?.name ?? ''
      const nextModels = oldModels.map((mm, i) => (i === editModelMidx ? mergeModelEntry(mm, model, tm.map) : mm))
      const nextProviders = providers.map((p, i) => (i === addModelIdx ? { ...p, models: nextModels } : p))
      // name 变更时同步更新角色绑定，避免角色 model 字符串与模型条目脱钩
      let nextRoles = cfg.roles as unknown as Record<string, RoleItem>
      if (oldName && oldName !== name) {
        nextRoles = { ...nextRoles }
        for (const rk2 of Object.keys(nextRoles)) {
          const rv = nextRoles[rk2] as Record<string, unknown>
          if (rv && rv.model === oldName) {
            nextRoles[rk2] = { ...(rv as RoleItem), model: name } as RoleItem
          }
        }
      }
      setCfg({ ...cfg, providers: nextProviders as unknown as ConfigPayload['providers'], roles: nextRoles })
      syncRoleModels(nextRoles as unknown as Record<string, unknown>)
    } else {
      patchProviderModels(addModelIdx, [...oldModels, model])
    }
    setEditModelMidx(-1)
    setShowAddModelModal(false)
  }
  const removeModel = (idx: number, midx: number) => {
    const p = providers[idx]
    if (!p) return
    const removed = (p.models ?? [])[midx]
    const nextModels = (p.models ?? []).filter((_, i) => i !== midx)
    let nextRoles = cfg.roles as unknown as Record<string, RoleItem>
    if (removed?.name) {
      const fallback = nextModels[0]?.name ?? ''
      nextRoles = { ...nextRoles }
      for (const rk of Object.keys(nextRoles)) {
        const rv = nextRoles[rk] as Record<string, unknown>
        if (rv && rv.provider_id === p.id && rv.model === removed.name) {
          nextRoles[rk] = { ...(rv as RoleItem), model: fallback } as RoleItem
        }
      }
    }
    setCfg({
      ...cfg,
      providers: providers.map((pp, i) => (i === idx ? { ...pp, models: nextModels } : pp)) as unknown as ConfigPayload['providers'],
      roles: nextRoles,
    })
    if (removed?.name) syncRoleModels(nextRoles as unknown as Record<string, unknown>)
  }
                                                                 
  const updateOpenCodeKey = (apiKey: string) => {
    setCfg({
      ...cfg,
      providers: providers.map((p) => (isOpenCode(String(p.id)) ? { ...p, api_key: apiKey } : p)) as unknown as ConfigPayload['providers'],
    })
  }
                                       
  const modelsOf = (providerId: string): ProviderModel[] =>
    providers.find((p) => p.id === providerId)?.models ?? []
  const switchRoleProvider = (key: string, providerId: string) => {
    const first = modelsOf(providerId)[0]
    setRole(key, { provider_id: providerId, ...(first ? { model: first.name } : {}) })
  }

                                        
                                             
  const cognitiveHints = (cfg.cognitive_hints as string) ?? ''
  const setCognitiveHints = (val: string) => {
    setCfg({ ...cfg, cognitive_hints: val })
  }
  const restoreCognitiveDefaults = async () => {
    const d = await fetchConfigDefaults()
    if (d && typeof d.cognitive_hints === 'string') {
      setCognitiveHints(d.cognitive_hints)
      setStatus({ text: '已恢复为内置默认（点「保存」生效）', cls: 'st-saved' })
    } else {
      setStatus({ text: '恢复默认失败：无法获取默认值', cls: 'st-error' })
    }
  }

  const restoreSceneDefault = async (key: string) => {
    let d = sceneDefaults
    if (!d) {
      const res = await fetchConfigDefaults()
      const map: Record<string, string> = {}
      for (const [k, v] of Object.entries(res?.scenes ?? {})) {
        map[k] = v?.system_prompt ?? ''
      }
      setSceneDefaults(map)
      d = map
    }
    patchScene(key, { system_prompt: d[key] ?? '' })
    setStatus({ text: '已恢复为内置默认（点「保存」生效）', cls: 'st-saved' })
  }

  const doSave = async () => {
    setSaving(true)
    setStatus({ text: '保存中…', cls: '' })
    const mcpErr = await (mcpRef.current?.save() ?? Promise.resolve(''))
    const payload: Record<string, unknown> = {
      providers: stripProviderVisionMarks(providers),
                                              
      deleted_providers: deletedIds.length > 0 ? deletedIds : undefined,
                                                                         
                               
                                                    
                              
                                                               
                               
                                                        
      budget: cfg.budget ?? {},
                                                 
                                                              
      llm: cfg.llm ?? {},
                                                                  
                                      
      preferences: cfg.preferences ?? {},
                                           
      roles: cfg.roles,
                                 
      cognitive_hints: cognitiveHints,
                                                             
      scenes: cfg.scenes ?? {},
                                                      
      knowledge_base_dir: cfg.knowledge_base_dir ?? '',
      web_search: cfg.web_search ?? {},
      image_gen: imageGen,
      video_gen: videoGen,
      trace_enabled: cfg.trace_enabled ?? false,
      notify_turn_end: cfg.notify_turn_end !== false,
      guards: cfg.guards ?? {},
      databases: {
        connections: dbConns,
        deleted_connections: dbDeletedIds.length > 0 ? dbDeletedIds : undefined,
        max_rows: cfg.databases?.max_rows ?? 200,
        timeout_s: cfg.databases?.timeout_s ?? 15,
      },
    }
                                             
    const res = await enqueueSave(() => saveConfig(payload))
    const personaErr = Object.keys(personas).length > 0
      ? await enqueueSave(() => savePersonas(personas)).then((r) => (r.ok ? '' : (r.error || '未知错误')))
      : ''
    setSaving(false)
    if (res.ok) {
      const dbUnsupported =
        dbConns.length > 0
        && !!res.config
        && !((res.config as unknown as Record<string, unknown>).databases)
      if (dbUnsupported) {
        setStatus({
          text: '数据库配置未保存：当前后端不支持数据库功能，请重启到最新后端后重试',
          cls: 'st-error',
        })
        setTimeout(() => setStatus({ text: '', cls: '' }), 8000)
        return
      }
      const saveIssues = [
        mcpErr ? `MCP 配置未保存：${mcpErr}` : '',
        personaErr ? `人设未保存：${personaErr}` : '',
      ].filter(Boolean)
      setStatus({
        text: saveIssues.length > 0 ? `已保存；${saveIssues.join('；')}` : '已保存',
        cls: saveIssues.length > 0 ? 'st-error' : 'st-saved',
      })
      setDbDeletedIds([])
      if (res.config) {
        setCfg(res.config)
                                                    
        syncRoleNames((res.config.roles ?? {}) as Record<string, unknown>)
        syncRoleDots((res.config.roles ?? {}) as Record<string, unknown>)
        syncRoleModels((res.config.roles ?? {}) as Record<string, unknown>)
                                              
        syncRoleEfforts((res.config.roles ?? {}) as Record<string, unknown>)
        syncRoleMeta(res.config)
                                                    
                                    
        setScenes(((res.config as { scenes?: Record<string, { name: string; builtin: boolean; system_prompt?: string }> } | null)?.scenes) ?? {})
        sessionStore.set({ notifyTurnEnd: res.config.notify_turn_end !== false })
      }
      setTimeout(() => setStatus({ text: '', cls: '' }), saveIssues.length > 0 ? 8000 : 2000)
    } else {
      setStatus({ text: `保存失败：${res.error ?? '未知错误'}（表单未改动，可重试）`, cls: 'st-error' })
    }
  }

                                               
  const selectKbFolder = async () => {
    const dir = await window.electronAPI.pickDirectory()
    if (!dir) return
    setCfg({ ...cfg, knowledge_base_dir: dir })
    setStatus({ text: '', cls: '' })
  }
  const clearKbFolder = () => {
    setCfg({ ...cfg, knowledge_base_dir: '' })
    setKbStatus(null)
  }
  const rebuildKbIndex = async () => {
    const dir = (cfg.knowledge_base_dir ?? '').trim()
    if (!dir) {
      setStatus({ text: '请先选择本地知识库文件夹', cls: 'st-error' })
      return
    }
    setKbBusy(true)
    setStatus({ text: '索引中…', cls: '' })
    const res = await reindexKnowledge(dir)
    setKbBusy(false)
    if (res.ok) {
      const n = res.indexed ?? res.scanned ?? 0
      setStatus({ text: `索引完成：扫描 ${res.scanned ?? 0} / 新增 ${res.changed ?? 0}（已索引 ${n} 个文档）`, cls: 'st-saved' })
      setCfg({ ...cfg, knowledge_base_dir: res.dir ?? dir })
      const k = await fetchKnowledgeStatus()
      if (k) setKbStatus(k)
      setTimeout(() => setStatus({ text: '', cls: '' }), 4000)
    } else {
      setStatus({ text: `索引失败：${res.error ?? '未知错误'}`, cls: 'st-error' })
    }
  }

                                                
  const renderCard = (p: ProviderItem) => {
    const i = providers.indexOf(p)
    return (
      <div key={String(p.id)} className="provider-card">
        <div className="provider-card-head">
          <input
            className="provider-name-field"
            type="text"
            value={String(p.name ?? '')}
            placeholder="供应商名称"
            aria-label="供应商名称"
            disabled={!!p.builtin}
            title={p.builtin ? '内置供应商，名称只读' : undefined}
            onChange={(e) => patchProvider(i, { name: e.target.value })}
          />
          <span className={`provider-badge${p.builtin ? ' provider-badge-builtin' : ''}`}>
            {p.builtin ? '内置' : '自定义'}
          </span>
          <ProviderTestButton p={p} model={providerTestModel(p, String((roles.main as RoleItem | undefined)?.model ?? ''))} />
          {!p.builtin && (
            <button className="provider-remove" onClick={() => void removeProvider(i)} title="删除供应商">
              删除供应商
            </button>
          )}
        </div>
        <div className="provider-fields">
          <div className="st-row">
            <label>API 地址</label>
            <input
              type="text"
              value={String(p.base_url ?? '')}
              placeholder="https://api.example.com/v1"
              disabled={!!p.builtin}
              title={p.builtin ? '内置供应商，地址只读（随 API 格式自动切换）' : undefined}
              onChange={(e) => patchProvider(i, { base_url: e.target.value })}
            />
          </div>
          <div className="st-row">
            <label>API Key</label>
            <input
              type={showKeys ? 'text' : 'password'}
              value={String(p.api_key ?? '')}
              placeholder="留空则不填"
              autoComplete="off"
              onChange={(e) => patchProvider(i, { api_key: e.target.value })}
            />
          </div>
          <div className="st-row">
            <label>API 格式</label>
            <select
              value={String(p.api_format ?? 'chat_completions')}
              onChange={(e) => {
                const fmt = e.target.value
                const patch: Record<string, unknown> = { api_format: fmt }
                                         
                if (p.builtin) {
                  const ep = BUILTIN_ENDPOINTS[String(p.id)]?.[fmt]
                  if (ep) patch.base_url = ep
                }
                patchProvider(i, patch)
              }}
            >
              <option value="chat_completions">chat_completions</option>
              <option value="responses">responses</option>
              <option value="anthropic">anthropic</option>
            </select>
          </div>
        </div>
        <div className="provider-models">
          <div className="provider-models-head">
            <span className="provider-models-title">模型列表</span>
            {!p.builtin && <button className="provider-add-model" onClick={() => addModel(i)}>＋ 添加模型</button>}
            {p.builtin && (
              <SyncModelsButton
                p={p}
                modelsUrl={p.id === 'deepseek' ? 'https://api.deepseek.com/models' : undefined}
                onSynced={(models) => mergeProviderModels(i, models)}
              />
            )}
          </div>
          {(p.models ?? []).length === 0 && <div className="provider-models-empty">暂无模型</div>}
          {(p.models ?? []).map((m, mi) => (
            <div key={String(m.name)} className="provider-model-row">
              <span className="provider-model-name">{m.name}</span>
              {!p.builtin && (
                <button
                  className="provider-model-edit"
                  title="编辑模型"
                  aria-label={`编辑模型 ${m.name}`}
                  onClick={() => startEditModel(i, mi)}
                >
                  ✎
                </button>
              )}
              <button
                className="provider-model-remove"
                title={p.builtin ? '删除模型（可再次同步恢复）' : '删除模型'}
                aria-label={`删除模型 ${m.name}`}
                onClick={() => removeModel(i, mi)}
              >
                ×
              </button>
            </div>
          ))}
        </div>
      </div>
    )
  }

                                             
  const sceneEntries = Object.entries(cfg?.scenes ?? {})
  // v3.88：「系统优化」为内部场景，设置面板内置场景列表不暴露
  const builtinScenes = sceneEntries.filter(([key, sc]) => sc.builtin && key !== 'system-optimization')
  const customScenes = sceneEntries.filter(([, sc]) => !sc.builtin)

  return (
    <div className="settings-backdrop" onClick={onClose}>
      <div className="settings-panel" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="设置">
        <div className="st-head">
          <b>设置</b>
          <button onClick={onClose}>关闭</button>
        </div>
        {                                      }
        <div className="settings-tabs">
          <button className={`settings-tab${tab === 'config' ? ' active' : ''}`} onClick={() => setTab('config')}>配置</button>
          <button className={`settings-tab${tab === 'access' ? ' active' : ''}`} onClick={() => setTab('access')}>接入</button>
          <button className={`settings-tab${tab === 'scenes' ? ' active' : ''}`} onClick={() => setTab('scenes')}>场景</button>
          <button className={`settings-tab${tab === 'skills' ? ' active' : ''}`} onClick={() => setTab('skills')}>技能</button>
          <button className={`settings-tab${tab === 'database' ? ' active' : ''}`} onClick={() => setTab('database')}>数据库</button>
          <button className={`settings-tab${tab === 'multimodal' ? ' active' : ''}`} onClick={() => setTab('multimodal')}>多模态</button>
          <button className={`settings-tab${tab === 'mcp' ? ' active' : ''}`} onClick={() => setTab('mcp')}>MCP</button>
        </div>
        <div className="st-body">
          {tab === 'access' && (
            <>
          {                                                     }
          <div className="provider-list">
            <div className="provider-list-head">
              <span className="provider-list-title">API 供应商</span>
              <button className="key-toggle" onClick={() => setShowKeys((v) => !v)} title={showKeys ? '隐藏 api_key' : '显示 api_key'}>
                {showKeys ? '隐藏密钥' : '显示密钥'}
              </button>
            </div>
            {                                      }
            {providers.filter((p) => !isOpenCode(String(p.id)) && p.builtin).map((p) => renderCard(p))}
            {(() => {
              const goIdx = providers.findIndex((p) => p.id === 'opencode-go')
              const zenIdx = providers.findIndex((p) => p.id === 'opencode-zen')
              const goP = goIdx >= 0 ? providers[goIdx] : null
              const zenP = zenIdx >= 0 ? providers[zenIdx] : null
              if (!goP) return null
              const mainModel = String((roles.main as RoleItem | undefined)?.model ?? '')
              const renderZone = (p: ProviderItem, idx: number, title: string, tag: string, free: boolean) => (
                <div className={`opencode-zone${free ? ' opencode-zone-free' : ''}`}>
                  <div className="opencode-zone-head">
                    <span>{title}</span>
                    <span className="opencode-zone-tag">{tag}</span>
                  </div>
                  <div className="st-row">
                    <label>API 地址</label>
                    <input
                      type="text"
                      value={String(p.base_url ?? '')}
                      disabled
                      title="内置供应商，地址只读（随 API 格式自动切换）"
                      onChange={() => undefined}
                    />
                  </div>
                  <div className="st-row">
                    <label>API 格式</label>
                    <select
                      value={String(p.api_format ?? 'chat_completions')}
                      onChange={(e) => {
                        const fmt = e.target.value
                        const patch: Record<string, unknown> = { api_format: fmt }
                        const ep = BUILTIN_ENDPOINTS[String(p.id)]?.[fmt]
                        if (ep) patch.base_url = ep
                        patchProvider(idx, patch)
                      }}
                    >
                      <option value="chat_completions">chat_completions</option>
                      <option value="responses">responses</option>
                      <option value="anthropic">anthropic</option>
                    </select>
                  </div>
                  <div className="provider-models">
                    <div className="provider-models-head">
                      <span className="provider-models-title">模型列表</span>
                      <SyncModelsButton p={p} onSynced={(models) => patchProviderModels(idx, models)} />
                    </div>
                    {(p.models ?? []).length === 0 && <div className="provider-models-empty">暂无模型，点击「同步模型」拉取套餐模型</div>}
                    {(p.models ?? []).map((m, mi) => (
                      <div key={String(m.name)} className="provider-model-row">
                        <span className="provider-model-name">{m.name}</span>
                        <button
                          className="provider-model-remove"
                          title="删除模型（可再次同步恢复）"
                          aria-label={`删除模型 ${m.name}`}
                          onClick={() => removeModel(idx, mi)}
                        >
                          ×
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )
              return (
                <div className="provider-card">
                  <div className="provider-card-head">
                    <input
                      className="provider-name-field"
                      type="text"
                      value="OpenCode"
                      disabled
                      title="内置供应商，名称只读"
                      onChange={() => undefined}
                    />
                    <span className="provider-badge provider-badge-builtin">内置</span>
                    <ProviderTestButton p={goP} model={providerTestModel(goP, mainModel)} />
                  </div>
                  <div className="st-row">
                    <label>API Key</label>
                    <input
                      type={showKeys ? 'text' : 'password'}
                      value={String(goP.api_key ?? '')}
                      placeholder="留空则不填"
                      autoComplete="off"
                      onChange={(e) => updateOpenCodeKey(e.target.value)}
                    />
                  </div>
                  {renderZone(goP, goIdx, '付费套餐', 'Go 套餐', false)}
                  {zenP ? renderZone(zenP, zenIdx, '免费套餐', 'Zen 免费', true) : null}
                </div>
              )
            })()}
            {/* 自定义供应商排在最后面 */}
            {providers.filter((p) => !isOpenCode(String(p.id)) && !p.builtin).map((p) => renderCard(p))}
            <button className="provider-add-btn" onClick={addProvider}>＋ 新增自定义供应商</button>
          </div>
            </>
          )}
          {tab === 'config' && (
            <>
          <div className="st-section">
            <h5>角色</h5>
            <div className="role-cards">
              {Object.entries(roles).map(([key, r]) => {
                const providerId = String(r.provider_id ?? '')
                const model = String(r.model ?? '')
                const effort = String(r.reasoning_effort ?? '')
                const models = modelsOf(providerId)
                const provForEffort = providers.find((p) => p.id === providerId)
                // 模型自定义推理档位入参（添加模型弹框配置）→ 档位滑块可选项取其 options
                const modelReasoning = (provForEffort?.models ?? []).find((m) => m.name === model)?.reasoning
                // v3.44：该角色绑定的 (provider, model) 可用档位（滑块从左到右；无默认档）
                const available = availableEfforts(
                  providerId,
                  model,
                  provForEffort?.api_format ?? 'chat_completions',
                  modelReasoning,
                )
                // 当前模型不在列表（历史自定义名）→ 追加占位 option 防止 select 显示为空
                const modelMissing = !!model && !models.some((m) => m.name === model)
                return (
                  <div key={key} className="role-card">
                    <div className="role-card-head">
                      {editingRoleName === key ? (
                        <input
                          className="role-card-name-input"
                          value={editRoleNameValue}
                          onChange={(e) => setEditRoleNameValue(e.target.value)}
                          onBlur={() => saveRoleName(key)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              e.preventDefault()
                              saveRoleName(key)
                            } else if (e.key === 'Escape') {
                              cancelEditRoleName()
                            }
                          }}
                          autoFocus
                          aria-label="编辑角色名称"
                        />
                      ) : (
                        <>
                          <span className="role-card-name">{String(r.name ?? '') || (ROLE_LABEL[key as RoleKey] ?? key)}</span>
                          <button
                            className="role-name-edit"
                            title="编辑角色名称"
                            aria-label={`编辑${ROLE_LABEL[key as RoleKey] ?? key}名称`}
                            onClick={() => startEditRoleName(key)}
                          >
                            <svg width="11" height="11" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                              <path d="M8.5 1.5l2 2L4 10H2V8L8.5 1.5z" />
                            </svg>
                          </button>
                        </>
                      )}
                      {/* v3.23：角色一字简称（属性面板角色圆点用，可编辑） */}
                      {editingRoleDot === key ? (
                        <input
                          className="role-card-dot-input"
                          value={editRoleDotValue}
                          maxLength={2}
                          onChange={(e) => setEditRoleDotValue(e.target.value)}
                          onBlur={() => saveRoleDot(key)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              e.preventDefault()
                              saveRoleDot(key)
                            } else if (e.key === 'Escape') {
                              cancelEditRoleDot()
                            }
                          }}
                          autoFocus
                          aria-label="编辑角色简称"
                        />
                      ) : (
                        <>
                          <span
                            className="role-card-dot"
                            style={{ background: ROLE_COLOR[key as RoleKey] }}
                            title="角色简称（属性面板圆点显示，点击编辑）"
                          >
                            {String(r.dot ?? '') || DEFAULT_ROLE_DOT_CHAR[key as RoleKey]}
                          </span>
                          <button
                            className="role-name-edit"
                            title="编辑角色简称"
                            aria-label={`编辑${ROLE_LABEL[key as RoleKey] ?? key}简称`}
                            onClick={() => startEditRoleDot(key)}
                          >
                            <svg width="11" height="11" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                              <path d="M8.5 1.5l2 2L4 10H2V8L8.5 1.5z" />
                            </svg>
                          </button>
                        </>
                      )}
                      <span className="role-card-effort">
                        {/* v3.44：思考档位滑块在角色名称同一行最右侧；
                            不再有「默认」档——最左 = 该模型支持的最低档；
                            config 空值（历史遗留/未配置）按最低档显示，拖动后落盘具体档位 */}
                        <EffortSlider
                          value={effort || modelReasoning?.default || ''}
                          onChange={(v) => setRole(key, { reasoning_effort: v })}
                          available={available}
                        />
                      </span>
                    </div>
                    <div className="role-card-fields">
                      <div className="st-row">
                        <label>供应商</label>
                        <select
                          value={providerId}
                          onChange={(e) => switchRoleProvider(key, e.target.value)}
                        >
                          {providers.map((p) => (
                            <option key={String(p.id)} value={String(p.id)}>{String(p.name || p.id)}</option>
                          ))}
                        </select>
                      </div>
                      <div className="st-row">
                        <label>模型</label>
                        <select value={model} onChange={(e) => setRole(key, { model: e.target.value })}>
                          {models.length === 0 && <option value="">（该供应商无模型）</option>}
                          {modelMissing && <option value={model}>{model}</option>}
                          {models.map((m) => (
                            <option key={m.name} value={m.name}>{m.label || m.name}</option>
                          ))}
                        </select>
                      </div>
                      <div
                        className="st-row"
                        title="开启后该角色直接接收用户图片；关闭则由开启多模态的临时工角色识图后以文本注入"
                      >
                        <input
                          id={`role-multimodal-${key}`}
                          type="checkbox"
                          checked={!!r.multimodal}
                          onChange={(e) => setRole(key, { multimodal: e.target.checked })}
                        />
                        <label htmlFor={`role-multimodal-${key}`}>多模态</label>
                      </div>
                      <div
                        className="st-row"
                        title="开启后该角色的系统提示词注入语言策略（正文与可见思考用简体中文）；关闭则不注入"
                      >
                        <input
                          id={`role-chinese-think-${key}`}
                          type="checkbox"
                          checked={!!r.chinese_think}
                          onChange={(e) => setRole(key, { chinese_think: e.target.checked })}
                        />
                        <label htmlFor={`role-chinese-think-${key}`}>中文思考</label>
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
          {/* v3.20（迭代 12 §4.3，详细设计 07 §4）：用户偏好设置——显式维护替代旧自动画像。
              只存用户明说的；notes 自由文本（风格约定/常用工具/禁忌）。
              清空即重置；随主「保存」按钮落盘（/api/config preferences）。 */}
          <div className="st-section">
            <h5>偏好（v3.20，显式设置 · 非推断）</h5>
            <div className="st-row">
              <label>皮肤</label>
              <select
                value={theme}
                onChange={(e) => {
                  const v = e.target.value as ThemePref
                  sessionStore.set({ theme: v })
                  applyThemePref(v)
                }}
              >
                <option value="auto">🌓 自动</option>
                <option value="dark">🌙 深色</option>
                <option value="light">☀️ 浅色</option>
              </select>
            </div>
            <div className="st-row">
              <label>备注（风格/常用工具/禁忌，≤1000 字符）</label>
              <textarea
                rows={4}
                value={String(cfg.preferences?.notes ?? '')}
                placeholder="如：回复要简短；代码注释用中文；项目规范见 project.md"
                onChange={(e) => setCfg({ ...cfg, preferences: { ...(cfg.preferences ?? {}), notes: e.target.value } })}
              />
            </div>
            <div className="st-row">
              <button type="button" onClick={() => setCfg({ ...cfg, preferences: { ...(cfg.preferences ?? {}), notes: '' } })}>清空</button>
            </div>
          </div>
          {/* 迭代 19：高级设置折叠——不常用项收纳（预算与成本 + 认知启发 + 角色人设 + 预算细调阈值/熔断/advice） */}
          <details className="st-section">
            <summary>高级设置</summary>
          <div className="st-section">
            <h5>任务结束桌面通知</h5>
            <div className="st-row">
              <label htmlFor="notify-turn-end">窗口不在前台时弹出系统通知</label>
              <input
                id="notify-turn-end"
                type="checkbox"
                checked={cfg.notify_turn_end !== false}
                onChange={(e) => setCfg({ ...cfg, notify_turn_end: e.target.checked })}
              />
              <span className="st-muted">任务完成 / 异常中断 / 手动中止时弹出；默认开启，只在窗口失焦时提醒</span>
            </div>
          </div>
          <div className="st-section">
            <h5>会话 trace 记录</h5>
            <div className="st-row">
              <label htmlFor="trace-enabled">记录工具调用与 LLM 交互</label>
              <input
                id="trace-enabled"
                type="checkbox"
                checked={!!cfg.trace_enabled}
                onChange={(e) => setCfg({ ...cfg, trace_enabled: e.target.checked })}
              />
              <span className="st-muted">
                开启后把工具调用 / LLM 交互写入 conversation_trace，供「任务工具统计」「LLM 交互记录」面板使用。
                默认关闭；对性能影响可忽略（异步批量落库）。保存后立即生效，无需重启。
              </span>
            </div>
          </div>
          <div className="st-section">
            <h5>DeepSeek 网页搜索 <span className="st-muted">（默认关闭，按次计费）</span></h5>
            <div className="st-row">
              <label htmlFor="deepseek-web-search">启用</label>
              <input
                id="deepseek-web-search"
                type="checkbox"
                checked={!!cfg.web_search?.deepseek_enabled}
                onChange={(e) => setCfg({ ...cfg, web_search: { ...(cfg.web_search ?? {}), deepseek_enabled: e.target.checked } })}
              />
              <span className="st-muted">
                开启后模型可用 web_search 联网搜索；web_fetch 优先由 DeepSeek 抓取（直接返回 Markdown），失败自动回落本地抓取。
                关闭时不注入工具、不产生任何调用。
              </span>
            </div>
            <div className="st-row">
              <label>专属 API Key</label>
              <input
                type={showKeys ? 'text' : 'password'}
                style={{ minWidth: 300 }}
                value={cfg.web_search?.deepseek_api_key ?? ''}
                placeholder="留空则复用 DeepSeek 供应商的 API Key"
                onChange={(e) => setCfg({ ...cfg, web_search: { ...(cfg.web_search ?? {}), deepseek_api_key: e.target.value } })}
              />
              <button type="button" onClick={() => setShowKeys((v) => !v)} title={showKeys ? '隐藏密钥' : '显示密钥'}>
                {showKeys ? '隐藏密钥' : '显示密钥'}
              </button>
            </div>
            <p className="st-muted">
              搜索走 /v1/tools/search，抓取走 /v1/tools/fetch。专属 Key 与对话模型分开配置，便于单独计量搜索费用；
              保存后立即生效，无需重启。
            </p>
          </div>
          <ScreenshotShortcutSection />
          {/* v3.59（形态画像退役 + 认知启发）：高级设置唯一新增项——
              认知启发整段可编辑系统提示词（注入主对话 system prompt，
              模型遇到对应情境自主选用；空=不注入）。 */}
          <div className="st-section">
            <div className="st-row">
              <h5 style={{ margin: 0 }}>认知启发系统提示词 <span className="st-muted">（注入主对话，情境触发式软引导）</span></h5>
              <button
                type="button"
                onClick={() => void restoreCognitiveDefaults()}
                title="恢复为代码内置默认提示词（点「保存」生效）"
              >恢复默认</button>
            </div>
            <div className="st-row">
              <textarea
                rows={14}
                style={{ width: '100%', fontFamily: 'ui-monospace, monospace', fontSize: 12 }}
                value={cognitiveHints}
                placeholder="整段编辑认知启发。空=不注入。默认：复杂需求先复述、与推理矛盾先确认、回答有据可依、正文言简意赅、用大白话并陈列事实证据。"
                onChange={(e) => setCognitiveHints(e.target.value)}
              />
            </div>
          </div>
          <div className="st-section">
            <h5>角色人设提示词 <span className="st-muted">（按角色注入 system prompt，留空=不注入）</span></h5>
            {ALL_ROLES.map((key) => (
              <div className="st-row st-persona-row" key={key}>
                <label htmlFor={`persona-${key}`}>
                  <span className="role-card-dot" style={{ background: ROLE_COLOR[key] }}>
                    {DEFAULT_ROLE_DOT_CHAR[key]}
                  </span>
                  {String(roles[key]?.name ?? '') || ROLE_LABEL[key] || key}
                </label>
                <textarea
                  id={`persona-${key}`}
                  rows={5}
                  value={personas[key] ?? ''}
                  placeholder="留空=不注入。填写后追加到该角色 system prompt 末尾。"
                  onChange={(e) => setPersonas({ ...personas, [key]: e.target.value })}
                />
              </div>
            ))}
            <p className="st-muted">
              大哥对应 host.md，其余角色各自对应同名文件；点「保存」写回 backend/prompts/personas/ 并立即生效。
            </p>
          </div>
          {/* v3.70：LLM 单次调用熔断（收敛：单轮累计熔断 guards.max_tool_input_tokens
              已退役，替换为两个单次调用参数——输入超限丢最旧历史、输出超限截断后
              注入「精简思考」重试一次。默认：输入 600000、输出 100000） */}
          <div className="st-row">
            <label>单次输入熔断</label>
            <input
              type="number" min={0} step={10000}
              value={Number(cfg.llm?.max_input_tokens ?? 600000)}
              onChange={(e) => setCfg({ ...cfg, llm: { ...(cfg.llm ?? {}), max_input_tokens: parseInt(e.target.value, 10) || 0 } })}
            />
            <span className="st-muted">单次 LLM 调用输入 token 上限，超限丢最旧历史后照常调用（默认 600000）</span>
          </div>
          <div className="st-row">
            <label>单次输出熔断</label>
            <input
              type="number" min={0} step={10000}
              value={Number(cfg.llm?.max_tokens ?? 100000)}
              onChange={(e) => setCfg({ ...cfg, llm: { ...(cfg.llm ?? {}), max_tokens: parseInt(e.target.value, 10) || 0 } })}
            />
            <span className="st-muted">单次 LLM 调用输出 token 上限（max_tokens），截断且为空时注入「精简思考」重试一次（默认 100000）</span>
          </div>
          <div className="st-row">
            <label>单次补丁上限</label>
            <input
              type="number" min={0} step={500}
              value={Number((cfg.guards as Record<string, unknown> | undefined)?.max_write_tokens ?? 10000)}
              onChange={(e) => {
                const v = parseInt(e.target.value, 10) || 0
                setCfg({ ...cfg, guards: { ...(cfg.guards ?? {}), max_write_tokens: v } })
              }}
            />
            <span className="st-muted">apply_patch 单次补丁 token 上限（guards.max_write_tokens，默认 10000）。超限会拒绝并提示按文件/按 hunk 分批。</span>
          </div>
          {/* v3.68：记忆文件位置提示（需求：去掉项目记忆 textarea 改为提示文件位置——
              全局记忆 + 项目记忆两个路径；内容直接用编辑器打开对应文件编辑，
              AI 每轮对话自动读取） */}
          <div className="st-section">
            <h5>记忆文件位置</h5>
            <div className="st-row">
              <label>全局记忆</label>
              <span className="st-muted">
                {cfg.memory_global_path || '~/.deepcollab/memory/global.md'}
                {!cfg.memory_global_path && '（默认路径，未配置）'}
              </span>
            </div>
            <div className="st-row">
              <label>项目记忆</label>
              <span className="st-muted">
                {projMem ? (projMem.path ? (projWorkspace && String(projMem.path).startsWith(projWorkspace)
                  ? String(projMem.path).slice(projWorkspace.length).replace(/^[\\/]+/, '')
                  : String(projMem.path)) : '（未配置路径）') : '（加载失败）'}
              </span>
            </div>
            <p className="st-muted">
              用编辑器直接打开对应 Markdown 文件编辑即可（应用启动时自动创建全局记忆空文件，创建项目时自动创建项目记忆空文件）。
              两者每轮对话自动注入：全局记忆跨项目共享，项目记忆仅当前项目有效。
            </p>
          </div>
          {/* v3.68：本地知识库——选择文件夹 + 清除 + 重建索引（机械 FTS5，0 LLM token）；
              重建后 AI 可经 search_knowledge_base 工具按关键词检索段落 */}
          <div className="st-section">
            <h5>本地知识库 <span className="st-muted">（选择文件夹 → 保存 → 重建索引）</span></h5>
            <div className="st-row">
              <label>知识库文件夹</label>
              <input
                type="text"
                readOnly
                value={cfg.knowledge_base_dir ?? ''}
                placeholder="未配置（点击「选择文件夹」绑定本地知识库目录）"
                title="点击选择文件夹"
                onClick={() => void selectKbFolder()}
              />
            </div>
            <div className="st-row">
              <button type="button" onClick={() => void selectKbFolder()}>选择文件夹</button>
              <button type="button" onClick={clearKbFolder} disabled={!cfg.knowledge_base_dir} title="清除知识库绑定（保存后生效）">清除</button>
              <button type="button" onClick={() => void rebuildKbIndex()} disabled={kbBusy || !cfg.knowledge_base_dir} title="扫描目录并重建关键词索引">
                {kbBusy ? '重建中…' : '重建索引'}
              </button>
              {kbStatus?.enabled && (
                <span className="st-muted">已索引 {kbStatus.total} 个文档</span>
              )}
            </div>
            <p className="st-muted">
              支持 .md / .txt / .rst 文档（递归扫描）。重建索引后，AI 在对话中可通过
              <code>search_knowledge_base</code> 工具按关键词检索知识库段落。
            </p>
          </div>
          </details>
            </>
          )}
          {tab === 'scenes' && (
            <div className="st-section">
              <h5>场景（系统提示词注入载体）</h5>
              <p className="st-muted">
                场景选择权交给用户：新会话强制必选，顶栏可中途切换（仅换提示词绑定，不折叠上下文；
                如需清理旧上下文请用输入框旁的「折叠上下文」）。
                内置场景不可删除，提示词可展开编辑；自定义场景可增删。
              </p>
              <div className="st-scene-group">
                <div className="st-scene-group-head">
                  <span>内置场景</span>
                  <span className="st-muted">（{builtinScenes.length} 个，点击展开编辑提示词）</span>
                </div>
                <div className="st-scene-list">
                  {builtinScenes.map(([key, sc]) => (
                    <details className="st-scene-card st-scene-builtin" key={key}>
                      <summary>
                        <span className="st-scene-name">{sc.name}</span>
                        <span className="st-scene-tag">内置</span>
                      </summary>
                      <textarea
                        className="st-scene-prompt"
                        rows={6}
                        value={sc.system_prompt ?? ''}
                        placeholder="留空 = 使用内置默认提示词"
                        onChange={(e) => patchScene(key, { system_prompt: e.target.value })}
                      />
                      <div className="st-scene-prompt-actions">
                        <button
                          type="button"
                          onClick={() => void restoreSceneDefault(key)}
                          title="恢复为内置默认提示词（点「保存」生效）"
                        >恢复默认</button>
                      </div>
                    </details>
                  ))}
                </div>
              </div>
              <div className="st-scene-group">
                <div className="st-scene-group-head">
                  <span>自定义场景</span>
                  <span className="st-muted">（{customScenes.length} 个）</span>
                </div>
                {customScenes.length === 0 ? (
                  <p className="st-muted">暂无自定义场景，在下方输入名称新增。</p>
                ) : (
                  <div className="st-scene-list">
                    {customScenes.map(([key, sc]) => (
                      <div className="st-scene-card st-scene-custom" key={key}>
                        <div className="st-scene-head">
                          <input
                            value={sc.name}
                            onChange={(e) => patchScene(key, { name: e.target.value })}
                            placeholder="场景名称"
                          />
                          <span className="st-scene-tag">自定义</span>
                          <button type="button" className="st-scene-del" onClick={() => removeScene(key)}>删除</button>
                        </div>
                        <textarea
                          className="st-scene-prompt"
                          rows={6}
                          value={sc.system_prompt ?? ''}
                          placeholder="系统提示词（注入每一轮 LLM 上下文；留空 = 使用默认提示词）"
                          onChange={(e) => patchScene(key, { system_prompt: e.target.value })}
                        />
                      </div>
                    ))}
                  </div>
                )}
                <div className="st-scene-add">
                  <input
                    value={newSceneName}
                    onChange={(e) => setNewSceneName(e.target.value)}
                    placeholder="新场景名称，回车或点击按钮添加"
                    onKeyDown={(e) => { if (e.key === 'Enter') addScene() }}
                  />
                  <button type="button" onClick={addScene} disabled={!newSceneName.trim()}>新增自定义场景</button>
                </div>
              </div>
            </div>
          )}
          {tab === 'skills' && (
            <div className="st-section">
              <h5>技能 <span className="st-muted">（内置技能只读；用户技能可禁用/启用或删除）</span></h5>
              {stateFileError && <div className="skill-state-error">{stateFileError}</div>}
              {skillsErr && <div className="skill-state-error">{skillsErr}</div>}
              <div className="skills-toolbar">
                <button type="button" aria-label="重载技能" onClick={reloadSkillsClick} disabled={skillsBusy}>重载技能</button>
                <span className="st-muted">用户技能目录：{userSkillsDir || '（未知）'}；将技能包（含 SKILL.md）放入后点「重载技能」</span>
              </div>
              {(skills ?? []).map((s) => (
                <div key={s.id} className={`skill-card${s.disabled ? ' skill-card-disabled' : ''}`}>
                  <div className="skill-card-head">
                    <span className="skill-name">{s.name}</span>
                    <span className="skill-version">v{s.version}</span>
                    <span className={`provider-badge ${s.origin === 'builtin' ? 'provider-badge-builtin' : 'provider-badge-user'}`}>{s.origin === 'builtin' ? '内置' : '用户'}</span>
                    <span className="skill-kind">{s.kind === 'state_machine' ? '状态机' : '方法'}</span>
                    {s.active_instances > 0 && <span className="skill-active-note">运行中（{s.active_instances}）</span>}
                  </div>
                  {(s.triggers ?? []).length > 0 && (
                    <div className="skill-triggers">
                      {(s.triggers ?? []).map((t) => <span key={t} className="skill-trigger">触发词：{t}</span>)}
                    </div>
                  )}
                  <div className="skill-desc">{s.description || '（无描述）'}</div>
                  {s.origin === 'user' && (
                    <div className="skill-actions">
                      <button type="button" aria-label={`${s.disabled ? '启用' : '禁用'}技能 ${s.id}`} onClick={() => toggleSkill(s)} disabled={skillsBusy}>{s.disabled ? '启用' : '禁用'}</button>
                      <button type="button" className="skill-delete-btn" aria-label={`删除技能 ${s.id}`} onClick={() => removeSkill(s)} disabled={skillsBusy}>删除</button>
                    </div>
                  )}
                </div>
              ))}
              {(skills ?? []).length === 0 && !skillsErr && <div className="st-muted">暂无已注册技能</div>}
              {skillLoadErrors.map((e) => (
                <div key={e.id} className="skill-card skill-card-error">
                  <div className="skill-card-head">
                    <span className="skill-name">{e.id}</span>
                    <span className="provider-badge provider-badge-user">加载失败</span>
                  </div>
                  {(e.errors ?? []).map((msg, i) => <div key={i} className="skill-desc">{msg}</div>)}
                </div>
              ))}
            </div>
          )}
          {tab === 'database' && (
            <div className="st-section">
              <h5>
                数据库
                <button type="button" className="key-toggle" aria-label="新建数据库连接" onClick={dbAdd}>新建连接</button>
              </h5>
              {dbConns.length === 0 && <div className="st-muted">暂无连接</div>}
              {dbConns.map((c, i) => (
                <div key={c.id || i} className={`provider-card${c.enabled === false ? ' db-card-disabled' : ''}`}>
                  <div className="provider-card-head">
                    <input
                      className="provider-name-field"
                      type="text"
                      value={c.name}
                      placeholder="连接名称"
                      aria-label="连接名称"
                      autoComplete="off"
                      onChange={(e) => dbPatch(i, { name: e.target.value })}
                    />
                    <span className={`provider-badge${c.enabled === false ? '' : ' provider-badge-user'}`}>
                      {c.enabled === false ? '已停用' : '已启用'}
                    </span>
                    <div className="provider-action">
                      <button
                        type="button"
                        className="provider-action-btn"
                        aria-label={`测试连接 ${c.name || c.id}`}
                        onClick={() => void dbTest(c)}
                        disabled={dbTesting === c.id}
                      >
                        {dbTesting === c.id ? '测试中…' : '测试连接'}
                      </button>
                    </div>
                    <button
                      type="button"
                      className="db-op-btn"
                      aria-label={`${c.enabled === false ? '启用' : '停用'}连接 ${c.name || c.id}`}
                      onClick={() => dbPatch(i, { enabled: c.enabled === false })}
                    >
                      {c.enabled === false ? '启用' : '停用'}
                    </button>
                    <button
                      type="button"
                      className="provider-remove"
                      aria-label={`删除连接 ${c.name || c.id}`}
                      onClick={() => void dbRemove(i)}
                    >
                      删除
                    </button>
                  </div>
                  <div className="provider-fields db-fields">
                    <div className="st-row db-field-full">
                      <label>类型</label>
                      <select value={c.type} onChange={(e) => dbPatch(i, { type: e.target.value })}>
                        {dbTypes.map((t) => (
                          <option key={t.type} value={t.type} disabled={!t.implemented}>
                            {t.label}{t.implemented ? '' : '（暂未支持）'}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="st-row">
                      <label>主机</label>
                      <input type="text" value={c.host} autoComplete="off" onChange={(e) => dbPatch(i, { host: e.target.value })} />
                    </div>
                    <div className="st-row">
                      <label>端口</label>
                      <input type="number" value={c.port} onChange={(e) => dbPatch(i, { port: Number(e.target.value) || c.port })} />
                    </div>
                    <div className="st-row">
                      <label>用户名</label>
                      <input type="text" value={c.user} autoComplete="off" onChange={(e) => dbPatch(i, { user: e.target.value })} />
                    </div>
                    <div className="st-row">
                      <label>口令</label>
                      <input
                        type={showKeys ? 'text' : 'password'}
                        value={c.password}
                        autoComplete="new-password"
                        placeholder="留空则不改动"
                        onChange={(e) => dbPatch(i, { password: e.target.value })}
                      />
                    </div>
                    <div className="st-row">
                      <label>数据库</label>
                      <input type="text" value={c.database} autoComplete="off" onChange={(e) => dbPatch(i, { database: e.target.value })} />
                    </div>
                    <div className="st-row">
                      <label>字符集</label>
                      <input type="text" value={c.charset} autoComplete="off" onChange={(e) => dbPatch(i, { charset: e.target.value })} />
                    </div>
                    <div className="st-row">
                      <label>行数上限</label>
                      <input type="number" value={c.max_rows} onChange={(e) => dbPatch(i, { max_rows: Number(e.target.value) || c.max_rows })} />
                    </div>
                    <div className="st-row">
                      <label>超时（秒）</label>
                      <input type="number" value={c.timeout_s} onChange={(e) => dbPatch(i, { timeout_s: Number(e.target.value) || c.timeout_s })} />
                    </div>
                  </div>
                  {dbTestResult[c.id] && (
                    <div className={dbTestResult[c.id].ok ? 'db-test-ok' : 'db-test-err'}>{dbTestResult[c.id].text}</div>
                  )}
                </div>
              ))}
            </div>
          )}
          {mcpMounted && (
            <div style={{ display: tab === 'mcp' ? undefined : 'none' }}>
              <McpPanel ref={mcpRef} />
            </div>
          )}
          {tab === 'multimodal' && (
            <>
              <ImageGenSection
                value={imageGen}
                providers={providers}
                onChange={patchImageGen}
              />
              <VideoGenSection
                value={videoGen}
                providers={providers}
                onChange={patchVideoGen}
              />
              <div className="st-section">
                <h5>语音生成 <span className="st-muted">（规划中，尚未接入）</span></h5>
                <div className="st-muted">后续在此配置语音合成（TTS）模型与音色。</div>
              </div>
            </>
          )}
        </div>
        <div className="st-foot">
          <span className={`st-status ${status.cls}`}>{status.text}</span>
          <button onClick={onClose}>取消</button>
          <button className="pc-ok" onClick={doSave} disabled={saving}>
            {saving ? '保存中…' : '保存'}
          </button>
        </div>
      </div>
      {/* 新增自定义供应商弹框：输入 url + api key，确认后才入列表 */}
      {showAddModal && (
        <div className="provider-add-backdrop" onClick={() => setShowAddModal(false)}>
          <div className="provider-add-modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="新增自定义供应商">
            <div className="provider-add-modal-head">
              <b>新增自定义供应商</b>
              <button onClick={() => setShowAddModal(false)} title="关闭" aria-label="关闭">×</button>
            </div>
            <div className="st-row">
              <label>供应商名称</label>
              <input type="text" value={addName} placeholder="自定义供应商" onChange={(e) => setAddName(e.target.value)} />
            </div>
            <div className="st-row">
              <label>API 地址</label>
              <input type="text" value={addUrl} placeholder="https://api.example.com/v1" onChange={(e) => setAddUrl(e.target.value)} />
            </div>
            <div className="st-row">
              <label>API Key</label>
              <input
                type={showKeys ? 'text' : 'password'}
                value={addKey}
                placeholder="留空则不填"
                autoComplete="off"
                onChange={(e) => setAddKey(e.target.value)}
              />
            </div>
            <div className="provider-add-modal-foot">
              <button onClick={() => setShowAddModal(false)}>取消</button>
              <button className="pc-ok" onClick={confirmAddProvider} disabled={!addUrl.trim()}>确认</button>
            </div>
          </div>
        </div>
      )}
      {/* 添加/编辑模型弹框（Electron 禁用 window.prompt，改为弹框输入） */}
      {showAddModelModal && (
        <div className="provider-add-backdrop" onClick={() => { setShowAddModelModal(false); setEditModelMidx(-1) }}>
          <div className="provider-add-modal provider-add-modal--model" onClick={(e) => e.stopPropagation()} role="dialog" aria-label={editModelMidx >= 0 ? '编辑模型' : '添加模型'}>
            <div className="provider-add-modal-head">
              <b>{editModelMidx >= 0 ? '编辑模型' : '添加模型'}</b>
              <button onClick={() => { setShowAddModelModal(false); setEditModelMidx(-1) }} title="关闭" aria-label="关闭">×</button>
            </div>
            <div className="st-row">
              <label>模型名称（必填）</label>
              <input type="text" value={addModelName} placeholder="如 glm-5.2" onChange={(e) => setAddModelName(e.target.value)} />
            </div>
            <div className="st-row">
              <label>显示名（可选）</label>
              <input type="text" value={addModelLabel} placeholder="如 GLM 5.2" onChange={(e) => setAddModelLabel(e.target.value)} />
            </div>
            <div className="st-row">
              <label>最大上下文长度（token）</label>
              <input
                type="number" min={0} step={1000}
                value={addModelCtx}
                placeholder="如 128000"
                onChange={(e) => setAddModelCtx(e.target.value)}
              />
            </div>
            <div className="provider-add-model-reason">
              <div className="provider-add-model-reason-title">
                推理档位入参（可选）
                <span className="provider-add-model-reason-tip">key / options / default 三项需同时填写或同时留空</span>
              </div>
              <div className="st-row">
                <label>key</label>
                <input
                  type="text"
                  value={addModelReasonKey}
                  placeholder="如 thinking_level / reasoning_effort"
                  onChange={(e) => setAddModelReasonKey(e.target.value)}
                />
              </div>
              <div className="st-row">
                <label>options</label>
                <input
                  type="text"
                  value={addModelReasonOptions}
                  placeholder="英文逗号隔开，如 low,high,max"
                  onChange={(e) => setAddModelReasonOptions(e.target.value)}
                />
              </div>
              <div className="st-row">
                <label>default</label>
                <input
                  type="text"
                  value={addModelReasonDefault}
                  placeholder="如 high"
                  onChange={(e) => setAddModelReasonDefault(e.target.value)}
                />
              </div>
            </div>
            <div className="provider-add-model-reason">
              <div className="provider-add-model-reason-title">
                思考档位映射（可选，JSON）
                <span className="provider-add-model-reason-tip">
                  {'键为档位 none / low / high / max，* 为未命中档位的兜底；值为请求片段，如 {"none": {"thinking": {"type": "disabled"}}}'}
                </span>
              </div>
              <textarea
                rows={3}
                value={addModelThinkingMap}
                placeholder='{"none": {"thinking": {"type": "disabled"}}, "high": {"thinking": {"type": "enabled"}}}'
                onChange={(e) => setAddModelThinkingMap(e.target.value)}
              />
              {thinkingMapError && <div className="provider-add-model-error">{thinkingMapError}</div>}
            </div>
            <div className="provider-add-modal-foot">
              <button onClick={() => { setShowAddModelModal(false); setEditModelMidx(-1) }}>取消</button>
              <button
                className="pc-ok"
                onClick={confirmAddModel}
                disabled={
                  !addModelName.trim() ||
                  [addModelReasonKey.trim(), addModelReasonOptions.trim(), addModelReasonDefault.trim()].filter(Boolean).length === 1 ||
                  [addModelReasonKey.trim(), addModelReasonOptions.trim(), addModelReasonDefault.trim()].filter(Boolean).length === 2 ||
                  !!thinkingMapError
                }
              >
                保存
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
