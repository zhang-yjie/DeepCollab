const EDIT_ITEMS = [
  { action: 'cut', label: '剪切', flag: 'canCut' },
  { action: 'copy', label: '复制', flag: 'canCopy' },
  { action: 'paste', label: '粘贴', flag: 'canPaste' },
]

function runAction(actions, name) {
  const fn = actions && actions[name]
  if (typeof fn === 'function') fn()
}

function buildContextMenuTemplate(params, actions) {
  const p = params || {}
  if (p.isEditable) {
    const flags = p.editFlags || {}
    return EDIT_ITEMS.map(({ action, label, flag }) => ({
      label,
      enabled: flags[flag] !== false,
      click: () => runAction(actions, action),
    }))
  }
  const selected = typeof p.selectionText === 'string' ? p.selectionText : ''
  if (!selected.trim()) return null
  return [{ label: '复制', enabled: true, click: () => runAction(actions, 'copy') }]
}

module.exports = { buildContextMenuTemplate }
