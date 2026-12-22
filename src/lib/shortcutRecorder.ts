// 录制式快捷键采集：把 KeyboardEvent 转成 Electron accelerator 字符串（如 Ctrl+Shift+S / Alt+A / F9）。
// 规则：必须包含 Ctrl/Alt/Shift/Super 至少一个修饰键；单独的 F1-F24 允许直接作为全局键；
// 无修饰键的字母/数字/命名键一律拒绝（全局热键会吞掉系统级按键，单键太危险）。
// 返回 null 表示本次按键不构成有效组合（调用方继续等待下一次按键）。

// 带修饰键才允许使用的 Electron 命名键 → accelerator 基键名
const NAMED_KEYS: Record<string, string> = {
  ' ': 'Space',
  Enter: 'Enter',
  Tab: 'Tab',
  Backspace: 'Backspace',
  Delete: 'Delete',
  Insert: 'Insert',
  Home: 'Home',
  End: 'End',
  PageUp: 'PageUp',
  PageDown: 'PageDown',
  Escape: 'Esc',
  ArrowUp: 'Up',
  ArrowDown: 'Down',
  ArrowLeft: 'Left',
  ArrowRight: 'Right',
}

// 修饰键本身（各平台命名差异）单独按下不构成组合
const MODIFIER_KEYS = new Set(['Shift', 'Control', 'Alt', 'Meta', 'AltGraph', 'CapsLock', 'NumLock', 'ScrollLock'])

export function eventToAccelerator(e: Pick<KeyboardEvent, 'key' | 'ctrlKey' | 'altKey' | 'shiftKey' | 'metaKey'>): string | null {
  const key = e.key
  if (!key) return null
  if (MODIFIER_KEYS.has(key)) return null
  const mods: string[] = []
  if (e.ctrlKey) mods.push('Ctrl')
  if (e.altKey) mods.push('Alt')
  if (e.shiftKey) mods.push('Shift')
  if (e.metaKey) mods.push('Super')
  let base: string
  if (/^F([1-9]|1[0-9]|2[0-4])$/.test(key)) {
    base = key // F1-F24 允许单键
  } else if (NAMED_KEYS[key]) {
    if (mods.length === 0) return null
    base = NAMED_KEYS[key]
  } else if (/^[a-z0-9]$/i.test(key)) {
    if (mods.length === 0) return null
    base = key.toUpperCase()
  } else {
    return null // 其余标点/未命名键：accelerator 不保证支持，拒绝并让用户换主键位
  }
  return [...mods, base].join('+')
}
