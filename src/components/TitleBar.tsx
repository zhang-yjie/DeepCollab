                                                                                    
                                                       
                                          
import { useEffect, useMemo, useState } from 'react'
import { sessionStore, toggleFlowCollapsed, useActiveConvId, useCfgProviders, useConversations, useRoleMeta, useRoleModels, useScenes, switchConversationScene } from '../store/session'
import { usePipelineActiveRole, usePipelineRunning } from '../store/pipeline'
import { toast } from '../store/dialog'
import type { RoleKey } from '../types'

                                                                   
                                   
export const PERMISSION_OPTIONS: { value: string; label: string; color: string }[] = [
  { value: 'plan', label: '计划', color: '#9ca3af' },
  { value: 'yolo', label: 'Yolo', color: '#ea580c' },
]

                                                                    
function WindowControls() {
  const [maximized, setMaximized] = useState(false)
  useEffect(() => {
    const api = window.electronAPI
    let unsub: (() => void) | undefined
    api
      .winIsMaximized()
      .then(setMaximized)
      .catch(() => undefined)
    unsub = api.onMaximizedChanged(setMaximized)
    return () => unsub?.()
  }, [])
  return (
    <div className="win-controls">
      <button className="win-btn" title="最小化" onClick={() => void window.electronAPI.winMinimize()}>
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
          <path d="M0 5h10" stroke="currentColor" strokeWidth="1" />
        </svg>
      </button>
      <button
        className="win-btn"
        title={maximized ? '还原' : '最大化'}
        onClick={() => void window.electronAPI.winMaximizeToggle()}
      >
        {maximized ? (
          <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
            <rect x="0.5" y="2.5" width="7" height="7" fill="none" stroke="currentColor" strokeWidth="1" />
            <path d="M2.5 2.5V0.5h7v7h-2" fill="none" stroke="currentColor" strokeWidth="1" />
          </svg>
        ) : (
          <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
            <rect x="0.5" y="0.5" width="9" height="9" fill="none" stroke="currentColor" strokeWidth="1" />
          </svg>
        )}
      </button>
      <button className="win-btn win-btn-close" title="关闭" onClick={() => void window.electronAPI.winClose()}>
        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true">
          <path d="M0 0l10 10M10 0L0 10" stroke="currentColor" strokeWidth="1" />
        </svg>
      </button>
    </div>
  )
}

                                         
// v3.88：「系统优化」为内部场景（系统优化会话专用），不向用户暴露——下拉不列出；
// EXPERTISE_TO_SCENE 保留映射仅为存量 optimize 会话显示当前场景名。
const SCENE_OPTIONS = ['软件开发', '文学创作', '文档整理', '头脑风暴', '知识充电', '知识问答']
                                                   
                                                 
const EXPERTISE_TO_SCENE: Record<string, string> = {
  programming: '软件开发',
  writing: '文学创作',
  office: '文档整理',
  brainstorming: '头脑风暴',
  'deep-learning': '知识充电',
  encyclopedia: '知识问答',
  'system-optimization': '系统优化',
}

                                          
                                                     
                                     
function ScenePicker() {
  const activeConvId = useActiveConvId()
  const conversations = useConversations()
  const scenes = useScenes()
  const rawScene = (activeConvId ? conversations.find((c) => c.id === activeConvId)?.expertise[0] : undefined) ?? ''
                                                                
                                                    
  const scene = rawScene ? (scenes[rawScene]?.name ?? EXPERTISE_TO_SCENE[rawScene] ?? rawScene) : ''
                                                         
                                                     
  const sceneOptions = useMemo(() => {
    if (Object.keys(scenes).length === 0) return SCENE_OPTIONS.map((s) => ({ value: s, label: s }))
    const opts = SCENE_OPTIONS.map((s) => ({ value: s, label: s }))
    for (const [k, sc] of Object.entries(scenes)) {
      if (!sc.builtin) opts.push({ value: k, label: sc.name || k })
    }
    return opts
  }, [scenes])
  const [sceneOpen, setSceneOpen] = useState(false)

                                     
  useEffect(() => {
    if (!sceneOpen) return
    const onDown = (e: MouseEvent) => {
      const t = e.target as HTMLElement
      if (t.closest('.tb-scene-picker') || t.closest('.tb-scene')) return
      setSceneOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [sceneOpen])

  const switchScene = async (value: string) => {
    setSceneOpen(false)
    const opt = sceneOptions.find((o) => o.value === value)
    if (!activeConvId || !opt || opt.label === scene) return
    const r = await switchConversationScene(activeConvId, value)
    if (!r.ok) {
      toast(r.error || '场景切换失败', 'error')
    } else if (r.switched) {
      toast(`已切换为「${opt.label}」`, 'success')
    }
  }

  return (
    <>
      <span className="tb-scene-wrap">
        <button
          className="tb-scene"
          onClick={() => setSceneOpen((v) => !v)}
          disabled={!activeConvId}
          title={activeConvId ? '切换场景（仅换提示词绑定，不折叠上下文；如需清理旧上下文请用输入框旁的「折叠上下文」）' : '请先选择会话'}
          aria-label="切换场景"
        >
          {scene || '尬聊中'} ⏷
        </button>
        {sceneOpen && (
          <div className="tb-scene-picker" role="dialog" aria-label="切换场景">
            {sceneOptions.map((o) => (
              <button
                key={o.value}
                className={`tb-scene-opt${o.label === scene ? ' tb-scene-opt-current' : ''}`}
                disabled={o.label === scene}
                onClick={() => void switchScene(o.value)}
              >
                {o.label}
                {o.label === scene ? '（当前）' : ''}
              </button>
            ))}
          </div>
        )}
      </span>
    </>
  )
}

                                   
                                                       
                                                                  
                        
function ActiveRoleBadge() {
  const activeRole = usePipelineActiveRole()
  const running = usePipelineRunning()
  const roleModels = useRoleModels()
  const roleMeta = useRoleMeta()
  const providers = useCfgProviders()
  const key = (activeRole ?? 'main') as RoleKey
  const providerId = roleMeta[key]?.provider_id ?? ''
  const providerName = String(providers.find((p) => String(p?.id ?? '') === providerId)?.name ?? '')
  const modelName = roleModels[key]
  return (
    <span className="tb-role" title="当前执行角色绑定的模型（设置面板可改）">
      <span className={`role-active-model${running ? ' working' : ''}`}>
        <i className="ram-dot" aria-hidden="true" />
        <span className="ram-model-name">{modelName || '默认模型'}</span>
        {providerName && <span className="ram-provider">{providerName}</span>}
      </span>
    </span>
  )
}

export function TitleBar() {
  return (
    <header className="title-bar">
      <span className="logo">Deep Collab</span>
      <button
        onClick={() => {
          const s = sessionStore.get()
          sessionStore.set({ settingsOpen: !s.settingsOpen })
        }}
      >
        设置
      </button>
      <button
        onClick={() => {
                                                       
          toggleFlowCollapsed()
        }}
      >
        概览
      </button>
      <ScenePicker />
      <ActiveRoleBadge />
      {                                                           }
      <WindowControls />
    </header>
  )
}
