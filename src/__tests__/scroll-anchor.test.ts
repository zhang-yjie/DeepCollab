// @vitest-environment jsdom
// 滚动锚定逻辑单元测试（jsdom 无布局，用 defineProperty/覆写 getBoundingClientRect 驱动）：
// 顶部插入后的 scrollTop 补偿、组锚捕获/对齐、加载触发判定、视口上方高度变化补偿。
import { describe, expect, it } from 'vitest'
import {
  AboveViewportHeightGuard,
  captureMessageAnchor,
  compensateScrollDelta,
  compensateToMessageAnchor,
  captureScroll,
  shouldLoadOlder,
  shouldLoadNewer,
} from '../lib/scrollAnchor'

interface FakeScroll { el: HTMLDivElement; getTop: () => number; setTop: (v: number) => void; setHeight: (v: number) => number }

function fakeContainer(scrollTop = 0, scrollHeight = 1000, clientHeight = 200): FakeScroll {
  const el = document.createElement('div')
  let top = scrollTop
  let height = scrollHeight
  let view = clientHeight
  Object.defineProperty(el, 'scrollTop', { get: () => top, set: (v: number) => { top = v } })
  Object.defineProperty(el, 'scrollHeight', { get: () => height, set: (v: number) => { height = v } })
  Object.defineProperty(el, 'clientHeight', { get: () => view, set: (v: number) => { view = v } })
  return { el, getTop: () => top, setTop: (v: number) => { top = v }, setHeight: (v: number) => (height = v) }
}

function rect(top: number, bottom: number): DOMRect {
  return { top, bottom, height: bottom - top, left: 0, right: 0, width: 0, x: 0, y: top, toJSON: () => ({}) } as DOMRect
}

describe('captureScroll / compensateScrollDelta', () => {
  it('按 scrollHeight 差修正 scrollTop（顶部插入更早消息场景）', () => {
    const c = fakeContainer(100, 1000)
    const before = captureScroll(c.el)
    c.setHeight(1300) // 顶部插入 300px 内容
    expect(compensateScrollDelta(c.el, before)).toBe(true)
    expect(c.getTop()).toBe(400)
  })

  it('高度无变化时不修正', () => {
    const c = fakeContainer(100, 1000)
    const before = captureScroll(c.el)
    expect(compensateScrollDelta(c.el, before)).toBe(false)
    expect(c.getTop()).toBe(100)
  })
})

describe('captureMessageAnchor / compensateToMessageAnchor', () => {
  it('捕获视口内第一条消息并按其位移补偿（不受流式底部增长影响）', () => {
    const c = fakeContainer(200, 2000)
    const m1 = document.createElement('div')
    m1.setAttribute('data-msg-id', '41')
    const m2 = document.createElement('div')
    m2.setAttribute('data-msg-id', '42')
    c.el.appendChild(m1)
    c.el.appendChild(m2)
    m1.getBoundingClientRect = () => rect(-500, -100) // 完全在视口上方
    c.el.getBoundingClientRect = () => rect(0, 600)
    // m2 在内容流中随 scrollTop 与顶部插入量联动（模拟浏览器布局）
    let inserted = 0
    m2.getBoundingClientRect = () => {
      const top = 10 + inserted - (c.getTop() - 200)
      return rect(top, top + 110)
    }
    const anchor = captureMessageAnchor(c.el)
    expect(anchor).toEqual({ msgId: '42', offsetTop: 10 })
    // 顶部插入 300px：g2 被推到视口相对 310，补偿后回到原视口位置
    inserted = 300
    expect(compensateToMessageAnchor(c.el, anchor!)).toBe(true)
    expect(c.getTop()).toBe(500)
    // 对齐后再次捕获应得到相同偏移（稳定）
    expect(captureMessageAnchor(c.el)).toEqual({ msgId: '42', offsetTop: 10 })
  })

  it('锚定消息不在 DOM（被卸载）时不修正', () => {
    const c = fakeContainer(200, 2000)
    c.el.getBoundingClientRect = () => rect(0, 600)
    expect(compensateToMessageAnchor(c.el, { msgId: 'gone', offsetTop: 10 })).toBe(false)
  })

  it('首个可见组跨越视口顶部：组内更早消息（完全在视口上方）高度变化被补偿', () => {
    // 场景：同组内 m1 在视口上方（如图片/折叠内容加载完成），m2 是首条可见消息；
    // m1 增高会把 m2 连同用户阅读点一起顶下去 → 需要同步补偿 scrollTop
    const c = fakeContainer(300, 3000)
    c.el.getBoundingClientRect = () => rect(0, 600)
    const m1 = document.createElement('div')
    m1.setAttribute('data-msg-id', '41')
    const m2 = document.createElement('div')
    m2.setAttribute('data-msg-id', '42')
    c.el.appendChild(m1)
    c.el.appendChild(m2)
    m1.getBoundingClientRect = () => rect(-900, -100) // 完全在视口上方
    m2.getBoundingClientRect = () => rect(50, 200) // 首条可见消息
    const guard = new AboveViewportHeightGuard()
    guard.attach(c.el)
    guard.setFollowSource(() => false)
    guard.reportHeight(m1, 400) // 基线
    guard.reportHeight(m1, 700) // m1 增高 300
    expect(c.getTop()).toBe(600)
    guard.destroy()
  })
})

describe('shouldLoadOlder（向上加载触发判定）', () => {
  it('接近顶部且允许时触发；加载中/无更多/空列表/未到顶不触发', () => {
    const c = fakeContainer(10, 5000)
    const ok = { loading: false, hasMore: true, msgCount: 10, thresholdPx: 64 }
    expect(shouldLoadOlder(c.el, ok)).toBe(true)
    expect(shouldLoadOlder(c.el, { ...ok, loading: true })).toBe(false)
    expect(shouldLoadOlder(c.el, { ...ok, hasMore: false })).toBe(false)
    expect(shouldLoadOlder(c.el, { ...ok, msgCount: 0 })).toBe(false)
    c.setTop(500)
    expect(shouldLoadOlder(c.el, ok)).toBe(false)
    expect(shouldLoadOlder(null, ok)).toBe(false)
  })
})

describe('shouldLoadNewer（向下加载触发判定）', () => {
  it('接近底部且下方有未加载内容时触发；加载中/无更多/空列表/远离底部不触发', () => {
    // scrollHeight 5000、视口 200：滚到 4700 时距底 100（未到线），滚到 4800 时距底 0（到线）
    const c = fakeContainer(4800, 5000, 200)
    const ok = { loading: false, hasNewer: true, msgCount: 10, thresholdPx: 64 }
    expect(shouldLoadNewer(c.el, ok)).toBe(true)
    expect(shouldLoadNewer(c.el, { ...ok, loading: true })).toBe(false)
    expect(shouldLoadNewer(c.el, { ...ok, hasNewer: false })).toBe(false)
    expect(shouldLoadNewer(c.el, { ...ok, msgCount: 0 })).toBe(false)
    c.setTop(4000) // 距底 800，远离底部
    expect(shouldLoadNewer(c.el, ok)).toBe(false)
    expect(shouldLoadNewer(null, ok)).toBe(false)
  })
})

describe('AboveViewportHeightGuard（视口上方异步高度变化补偿）', () => {
  it('视口上方消息块变高时同步补偿 scrollTop', () => {
    const c = fakeContainer(300, 3000)
    c.el.getBoundingClientRect = () => rect(0, 600)
    const img = document.createElement('div')
    img.getBoundingClientRect = () => rect(-900, -100) // 整块在视口上方
    c.el.appendChild(img)
    const guard = new AboveViewportHeightGuard()
    guard.attach(c.el)
    guard.setFollowSource(() => false)
    guard.reportHeight(img, 400) // 记基线
    guard.reportHeight(img, 700) // 图片加载后变高 300
    expect(c.getTop()).toBe(600)
    guard.destroy()
  })

  it('上滚阅读（非贴底）时视口内/下方的高度变化不补偿', () => {
    const c = fakeContainer(300, 3000)
    c.el.getBoundingClientRect = () => rect(0, 600)
    const below = document.createElement('div')
    below.getBoundingClientRect = () => rect(700, 900) // 视口下方
    c.el.appendChild(below)
    const guard = new AboveViewportHeightGuard()
    guard.attach(c.el)
    guard.setFollowSource(() => false)
    guard.reportHeight(below, 200)
    guard.reportHeight(below, 500)
    expect(c.getTop()).toBe(300)
    guard.destroy()
  })

  it('贴底跟随时任何高度变化都直接贴底（视口上方与下方块一并覆盖）', () => {
    const c = fakeContainer(300, 3000)
    c.el.getBoundingClientRect = () => rect(0, 600)
    const below = document.createElement('div')
    below.getBoundingClientRect = () => rect(700, 900) // 视口下方
    c.el.appendChild(below)
    const guard = new AboveViewportHeightGuard()
    guard.attach(c.el)
    guard.setFollowSource(() => true)
    guard.reportHeight(below, 200)
    guard.reportHeight(below, 500)
    expect(c.getTop()).toBe(3000)
    const above = document.createElement('div')
    above.getBoundingClientRect = () => rect(-900, -100)
    c.el.appendChild(above)
    guard.reportHeight(above, 100)
    guard.reportHeight(above, 400)
    expect(c.getTop()).toBe(3000)
    c.setTop(100)
    guard.reportHeight(above, 500)
    expect(c.getTop()).toBe(3000)
    guard.destroy()
  })

  it('连续多次高度变化逐次累积补偿；destroy 后不再补偿', () => {
    const c = fakeContainer(300, 3000)
    c.el.getBoundingClientRect = () => rect(0, 600)
    const node = document.createElement('div')
    node.getBoundingClientRect = () => rect(-900, -100) // 视口上方
    c.el.appendChild(node)
    const guard = new AboveViewportHeightGuard()
    guard.attach(c.el)
    guard.setFollowSource(() => false)
    guard.reportHeight(node, 100) // 基线
    guard.reportHeight(node, 130) // +30
    guard.reportHeight(node, 160) // +30（Markdown/图片等连续异步变化）
    expect(c.getTop()).toBe(360)
    guard.destroy()
    guard.reportHeight(node, 1000) // 销毁后只记基线不补偿
    expect(c.getTop()).toBe(360)
    // 重新挂载后恢复补偿能力（卸载重挂载生命周期）
    guard.attach(c.el)
    guard.setFollowSource(() => false)
    guard.reportHeight(node, 160)
    guard.reportHeight(node, 360)
    expect(c.getTop()).toBe(560)
    guard.destroy()
  })

  it('已卸载的消息块（脱离布局、尺寸归零）高度变化不补偿', () => {
    const c = fakeContainer(300, 3000)
    c.el.getBoundingClientRect = () => rect(0, 600)
    const node = document.createElement('div')
    node.setAttribute('data-msg-id', '12')
    let r = rect(-900, -100)
    node.getBoundingClientRect = () => r
    c.el.appendChild(node)
    const guard = new AboveViewportHeightGuard()
    guard.attach(c.el)
    guard.setFollowSource(() => false)
    guard.reportHeight(node, 802)
    r = rect(0, 0)
    guard.reportHeight(node, 0)
    expect(c.getTop()).toBe(300)
    guard.destroy()
  })

  it('同 id 重建的节点沿用旧基线：重建本身不补偿，其后的真实高度变化照常补偿', () => {
    const c = fakeContainer(300, 3000)
    c.el.getBoundingClientRect = () => rect(0, 600)
    const oldNode = document.createElement('div')
    oldNode.setAttribute('data-msg-id', '12')
    oldNode.getBoundingClientRect = () => rect(-900, -100)
    c.el.appendChild(oldNode)
    const guard = new AboveViewportHeightGuard()
    guard.attach(c.el)
    guard.setFollowSource(() => false)
    guard.reportHeight(oldNode, 800)
    c.el.removeChild(oldNode)
    const newNode = document.createElement('div')
    newNode.setAttribute('data-msg-id', '12')
    newNode.getBoundingClientRect = () => rect(-900, -100)
    c.el.appendChild(newNode)
    guard.refresh()
    guard.reportHeight(newNode, 800)
    expect(c.getTop()).toBe(300)
    guard.reportHeight(newNode, 1100)
    expect(c.getTop()).toBe(600)
    guard.destroy()
  })
})
