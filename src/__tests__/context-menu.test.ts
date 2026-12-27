import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join } from 'node:path'
import { describe, expect, it, vi } from 'vitest'

type MenuItem = { label: string; enabled: boolean; click: () => void }
type CtxParams = { isEditable?: boolean; selectionText?: string; editFlags?: Record<string, boolean> }
type CtxActions = { cut?: () => void; copy?: () => void; paste?: () => void }

const ROOT = process.cwd()
const requireCjs = createRequire(import.meta.url)
const { buildContextMenuTemplate } = requireCjs(join(ROOT, 'electron', 'context-menu.cjs')) as {
  buildContextMenuTemplate: (params?: CtxParams, actions?: CtxActions) => MenuItem[] | null
}

const actions = () => ({ cut: vi.fn(), copy: vi.fn(), paste: vi.fn() })

describe('右键菜单模板', () => {
  it('输入区（可编辑）返回剪切/复制/粘贴三项，enabled 跟随 editFlags', () => {
    const a = actions()
    const items = buildContextMenuTemplate({ isEditable: true, editFlags: { canCut: false, canCopy: true, canPaste: true } }, a) ?? []
    expect(items.map((i) => i.label)).toEqual(['剪切', '复制', '粘贴'])
    expect(items.map((i) => i.enabled)).toEqual([false, true, true])
    items.forEach((i) => i.click())
    expect(a.cut).toHaveBeenCalledTimes(1)
    expect(a.copy).toHaveBeenCalledTimes(1)
    expect(a.paste).toHaveBeenCalledTimes(1)
  })

  it('消息展示区选中文字时只返回复制一项，点击调用 copy', () => {
    const a = actions()
    const items = buildContextMenuTemplate({ isEditable: false, selectionText: '选中的消息文字' }, a) ?? []
    expect(items.map((i) => i.label)).toEqual(['复制'])
    expect(items[0].enabled).toBe(true)
    items[0].click()
    expect(a.copy).toHaveBeenCalledTimes(1)
  })

  it('未选中文字且不可编辑时不弹菜单（返回 null）', () => {
    expect(buildContextMenuTemplate({ isEditable: false, selectionText: '' }, actions())).toBeNull()
    expect(buildContextMenuTemplate({ isEditable: false, selectionText: '  \n\t ' }, actions())).toBeNull()
    expect(buildContextMenuTemplate({}, actions())).toBeNull()
  })
})

describe('main 进程接线（源码契约）', () => {
  it('main.cjs 注册 context-menu 监听并弹出原生菜单', () => {
    const src = readFileSync(join(ROOT, 'electron', 'main.cjs'), 'utf8')
    expect(src).toContain("win.webContents.on('context-menu'")
    expect(src).toContain('Menu.buildFromTemplate(template).popup({ window: win })')
    expect(src).toContain("require('./context-menu.cjs')")
  })
})
