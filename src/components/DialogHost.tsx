                                                                 
                                                
import { resolveConfirm, resolveScenePick, useConfirm, useScenePick, useToasts } from '../store/dialog'

export function DialogHost() {
  const confirm = useConfirm()
  const scenePick = useScenePick()
  const toasts = useToasts()

  return (
    <>
      {scenePick && (
        <div
          className="dialog-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="选择场景"
          onClick={() => resolveScenePick(null)}
        >
          <div className="dialog-card" onClick={(e) => e.stopPropagation()}>
            <div className="dialog-title">{scenePick.title ?? '选择场景'}</div>
            <div className="dialog-message">
              {scenePick.message ?? '新会话需要选择一个场景（可中途在顶栏切换）：'}
            </div>
            <div className="scene-pick-grid">
              {scenePick.scenes.map((sc) => (
                <button
                  key={sc.key}
                  className="scene-pick-opt"
                  onClick={() => resolveScenePick(sc.key)}
                >
                  <span className="scene-pick-name">{sc.name}</span>
                  <span className="scene-pick-tag">{sc.builtin ? '内置' : '自定义'}</span>
                </button>
              ))}
            </div>
            <div className="dialog-actions">
              <button onClick={() => resolveScenePick(null)}>取消</button>
            </div>
          </div>
        </div>
      )}
      {confirm && (
        <div
          className="dialog-backdrop"
          role="alertdialog"
          aria-modal="true"
          aria-label={confirm.title}
          onClick={() => resolveConfirm(false)}
        >
          <div className="dialog-card" onClick={(e) => e.stopPropagation()}>
            <div className="dialog-title">{confirm.title}</div>
            <div className="dialog-message">{confirm.message}</div>
            <div className="dialog-actions">
              <button onClick={() => resolveConfirm(false)}>{confirm.cancelText ?? '取消'}</button>
              <button className={confirm.danger ? 'dialog-danger' : 'dialog-ok'} onClick={() => resolveConfirm(true)} autoFocus>
                {confirm.okText ?? '确认'}
              </button>
            </div>
          </div>
        </div>
      )}
      <div className="toast-stack" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.kind}`}>
            {t.kind === 'success' ? '✓ ' : t.kind === 'error' ? '✕ ' : 'ℹ '}
            {t.text}
          </div>
        ))}
      </div>
    </>
  )
}
