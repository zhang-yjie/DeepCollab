import { describe, expect, it } from 'vitest'
import { eventToAccelerator } from '../lib/shortcutRecorder'

function ev(partial: Partial<KeyboardEvent>): KeyboardEvent {
  return {
    key: '',
    ctrlKey: false,
    altKey: false,
    shiftKey: false,
    metaKey: false,
    ...partial,
  } as KeyboardEvent
}

describe('eventToAccelerator', () => {
  it('微信同款 Alt+A', () => {
    expect(eventToAccelerator(ev({ key: 'a', altKey: true }))).toBe('Alt+A')
  })
  it('Ctrl+Shift+S 完整修饰链', () => {
    expect(eventToAccelerator(ev({ key: 's', ctrlKey: true, shiftKey: true }))).toBe('Ctrl+Shift+S')
  })
  it('F 键允许单键使用', () => {
    expect(eventToAccelerator(ev({ key: 'F9' }))).toBe('F9')
  })
  it('仅按修饰键不构成组合', () => {
    expect(eventToAccelerator(ev({ key: 'Shift', shiftKey: true }))).toBeNull()
    expect(eventToAccelerator(ev({ key: 'Control', ctrlKey: true }))).toBeNull()
    expect(eventToAccelerator(ev({ key: 'Alt', altKey: true }))).toBeNull()
    expect(eventToAccelerator(ev({ key: 'Meta', metaKey: true }))).toBeNull()
  })
  it('无修饰键的字母/数字拒绝（防止吞掉打字）', () => {
    expect(eventToAccelerator(ev({ key: 'a' }))).toBeNull()
    expect(eventToAccelerator(ev({ key: '1' }))).toBeNull()
  })
  it('命名键需带修饰键并映射为 accelerator 名称', () => {
    expect(eventToAccelerator(ev({ key: 'Enter', ctrlKey: true }))).toBe('Ctrl+Enter')
    expect(eventToAccelerator(ev({ key: ' ', ctrlKey: true, altKey: true }))).toBe('Ctrl+Alt+Space')
    expect(eventToAccelerator(ev({ key: 'ArrowUp', ctrlKey: true, shiftKey: true }))).toBe('Ctrl+Shift+Up')
  })
  it('无修饰键的命名键拒绝', () => {
    expect(eventToAccelerator(ev({ key: 'Enter' }))).toBeNull()
  })
  it('标点等未命名键拒绝', () => {
    expect(eventToAccelerator(ev({ key: '/', ctrlKey: true }))).toBeNull()
  })
  it('修饰键顺序固定为 Ctrl+Alt+Shift+Super', () => {
    expect(eventToAccelerator(ev({ key: 'k', shiftKey: true, ctrlKey: true, metaKey: true, altKey: true }))).toBe('Ctrl+Alt+Shift+Super+K')
  })
})
