                                                                        
import { send } from '../hooks/ws-manager'
import type { PermissionInfo } from '../store/session'

export function PermissionModal({ permission, onClose }: { permission: PermissionInfo; onClose: () => void }) {
  return (
    <div className="perm-backdrop" onClick={onClose}>
      <div className="perm-card" onClick={(e) => e.stopPropagation()}>
        <h4>🔒 权限请求</h4>
        {permission.message ? (
          <p className="perm-msg">{permission.message}</p>
        ) : (
          <p className="perm-msg">
            工具 <b>{permission.tool}</b> 请求访问：{permission.path}
          </p>
        )}
        <p className="perm-hint">30 秒内未响应将视为拒绝</p>
        <div className="perm-actions">
          <button
            className="perm-allow"
            onClick={() => {
              send({ type: 'permission_response', allowed: true, conversation_id: permission.conversationId, request_id: permission.requestId })
              onClose()
            }}
          >
            允许
          </button>
          <button
            className="perm-deny"
            onClick={() => {
              send({ type: 'permission_response', allowed: false, conversation_id: permission.conversationId, request_id: permission.requestId })
              onClose()
            }}
          >
            拒绝
          </button>
        </div>
      </div>
    </div>
  )
}
