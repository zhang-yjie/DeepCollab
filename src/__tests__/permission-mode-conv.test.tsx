// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import { fetchConversationsRaw, saveConvPermissionMode, sessionStore, setConvPermissionMode, usePermissionMode } from '../store/session'
import { PERMISSION_OPTIONS } from '../components/TitleBar'

const apiFetchMock = vi.fn()

vi.mock('../api', () => ({
  apiFetch: (url: string, init?: RequestInit) => apiFetchMock(url, init),
}))

function Probe() {
  return <div>perm:{usePermissionMode()}</div>
}

afterEach(() => {
  cleanup()
  apiFetchMock.mockReset()
})

describe('会话级权限模式（跟随会话）', () => {
  it('fetchConversationsRaw 映射后端 permission_mode，缺省为空串', async () => {
    apiFetchMock.mockResolvedValue({
      ok: true,
      json: async () => ({
        conversations: [
          { id: 'c1', title: 'a', permission_mode: 'yolo', mode: '', cost_total: 0, tokens_total: 0, updated_at: '', created_at: '', project_id: '', expertise: [], skill: '' },
          { id: 'c2', title: 'b', mode: '', cost_total: 0, tokens_total: 0, updated_at: '', created_at: '', project_id: '', expertise: [], skill: '' },
        ],
      }),
    })
    const items = await fetchConversationsRaw()
    expect(items).not.toBeNull()
    expect(items![0].permissionMode).toBe('yolo')
    expect(items![1].permissionMode).toBe('')
  })

  it('usePermissionMode 优先当前会话覆盖，无覆盖回落全局默认', async () => {
    sessionStore.set({
      conversations: [
        { id: 'c1', title: 'a', expertise: [], skill: '', mode: '', permissionMode: 'yolo', costTotal: 0, tokensTotal: 0, updatedAt: '', createdAt: '', projectId: '', starred: false },
        { id: 'c2', title: 'b', expertise: [], skill: '', mode: '', permissionMode: '', costTotal: 0, tokensTotal: 0, updatedAt: '', createdAt: '', projectId: '', starred: false },
      ],
      activeConvId: 'c1',
    })
    render(<Probe />)
    expect(screen.getByText('perm:yolo')).toBeTruthy()

    act(() => {
      sessionStore.set({ activeConvId: 'c2' })
    })
    expect(screen.getByText(`perm:${sessionStore.get().permissionMode}`)).toBeTruthy()
  })

  it('setConvPermissionMode 只更新目标会话', () => {
    sessionStore.set({
      conversations: [
        { id: 'c1', title: 'a', expertise: [], skill: '', mode: '', permissionMode: 'yolo', costTotal: 0, tokensTotal: 0, updatedAt: '', createdAt: '', projectId: '', starred: false },
        { id: 'c2', title: 'b', expertise: [], skill: '', mode: '', permissionMode: 'yolo', costTotal: 0, tokensTotal: 0, updatedAt: '', createdAt: '', projectId: '', starred: false },
      ],
    })
    act(() => {
      setConvPermissionMode('c1', 'plan')
    })
    const convs = sessionStore.get().conversations
    expect(convs.find((c) => c.id === 'c1')!.permissionMode).toBe('plan')
    expect(convs.find((c) => c.id === 'c2')!.permissionMode).toBe('yolo')
  })

  it('目标会话不在 conversations 列表时 setConvPermissionMode 后立即可用（新建会话未刷新场景）', () => {
    // 模拟刚新建的系统优化会话：activeConvId 已切到新会话，但会话列表尚未刷新（conversations 里没有它）
    sessionStore.set({ conversations: [], activeConvId: 'sys-opt-new', convPermissionModes: {} })
    render(<Probe />)
    expect(screen.getByText(`perm:${sessionStore.get().permissionMode}`)).toBeTruthy()

    act(() => {
      setConvPermissionMode('sys-opt-new', 'plan')
    })
    expect(screen.getByText('perm:plan')).toBeTruthy()
    // 目标会话不在列表内时不应污染 conversations
    expect(sessionStore.get().conversations).toEqual([])

    // 清理 store，避免污染其它用例
    sessionStore.set({ conversations: [], activeConvId: '', convPermissionModes: {} })
  })

  it('saveConvPermissionMode 调会话级 PUT 并透传结果', async () => {
    apiFetchMock.mockResolvedValue({ ok: true, json: async () => ({ ok: true, permission_mode: 'yolo' }) })
    const res = await saveConvPermissionMode('c1', 'yolo')
    expect(res.ok).toBe(true)
    expect(apiFetchMock).toHaveBeenCalledWith(
      '/api/conversations/c1/permission-mode',
      expect.objectContaining({ method: 'PUT' }),
    )
  })

  it('权限选项收敛为计划与 Yolo 两档', () => {
    expect(PERMISSION_OPTIONS.map((o) => o.value)).toEqual(['plan', 'yolo'])
  })
})
