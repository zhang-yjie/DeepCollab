// 消息区滚动锚定工具（分页加载历史消息时保持阅读位置）。
//
// 三类能力：
// 1) captureScroll + compensateScrollDelta：按 scrollHeight 差修正 scrollTop
//    （适用于明确的整树高度变化场景）；
// 2) captureMessageAnchor + compensateToMessageAnchor：以「视口内第一条消息」为锚，
//    顶部插入更早消息 / 从最新侧卸载消息后，把该条重新对齐到原视口位置。
//    消息级锚点覆盖「首个可见组跨越视口顶部、组内更早消息高度变化」的场景；
// 3) AboveViewportHeightGuard：ResizeObserver 监测「完全位于视口上方」的消息条目
//    高度变化（图片加载、Markdown/代码块渲染、折叠展开等异步高度变化），
//    实时修正 scrollTop。视口内/视口下方的变化不干预。
//
// 注意：.chat-area 需设置 overflow-anchor: none，禁用浏览器原生滚动锚定，
// 避免与上述补偿叠加造成双重修正。

export interface ScrollSnapshot {
  scrollTop: number
  scrollHeight: number
}

export function captureScroll(el: HTMLElement): ScrollSnapshot {
  return { scrollTop: el.scrollTop, scrollHeight: el.scrollHeight }
}

/** 顶部内容增删后按 scrollHeight 差修正 scrollTop；发生修正返回 true。 */
export function compensateScrollDelta(el: HTMLElement, before: ScrollSnapshot): boolean {
  const delta = el.scrollHeight - before.scrollHeight
  if (delta === 0) return false
  el.scrollTop = before.scrollTop + delta
  return true
}

export interface MessageAnchor {
  msgId: string
  offsetTop: number
}

/**
 * 捕获消息锚：视口内（未被滚过头顶的）第一条消息，及其相对滚动容器顶部的偏移。
 * 找不到可见消息时退化为第一条（jsdom/零高度布局下保持可用）。
 */
export function captureMessageAnchor(el: HTMLElement): MessageAnchor | null {
  const nodes = el.querySelectorAll<HTMLElement>('[data-msg-id]')
  if (nodes.length === 0) return null
  const crect = el.getBoundingClientRect()
  for (const node of Array.from(nodes)) {
    const rect = node.getBoundingClientRect()
    if (rect.bottom > crect.top + 1) {
      return { msgId: node.getAttribute('data-msg-id') ?? '', offsetTop: rect.top - crect.top }
    }
  }
  const first = nodes[0]
  return { msgId: first.getAttribute('data-msg-id') ?? '', offsetTop: first.getBoundingClientRect().top - crect.top }
}

/** 顶部内容增删后，把锚定消息重新对齐到原视口偏移；发生修正返回 true。 */
export function compensateToMessageAnchor(el: HTMLElement, anchor: MessageAnchor): boolean {
  if (!anchor.msgId) return false
  const node = el.querySelector(`[data-msg-id="${anchor.msgId}"]`)
  if (!node) return false
  const crect = el.getBoundingClientRect()
  const delta = node.getBoundingClientRect().top - crect.top - anchor.offsetTop
  if (delta === 0) return false
  el.scrollTop += delta
  return true
}

/** 是否应触发向上加载更早消息：容器接近顶部、未在加载中、还有更早历史。 */
export function shouldLoadOlder(
  el: HTMLElement | null,
  opts: { loading: boolean; hasMore: boolean; msgCount: number; thresholdPx?: number },
): boolean {
  if (!el || opts.loading || !opts.hasMore || opts.msgCount === 0) return false
  return el.scrollTop <= (opts.thresholdPx ?? 64)
}

/** 是否应触发向下加载更新消息：容器接近底部、未在加载中、下方还有未加载内容。 */
export function shouldLoadNewer(
  el: HTMLElement | null,
  opts: { loading: boolean; hasNewer: boolean; msgCount: number; thresholdPx?: number },
): boolean {
  if (!el || opts.loading || !opts.hasNewer || opts.msgCount === 0) return false
  if (el.scrollHeight <= el.clientHeight) return false // 内容不足一屏（无滚动）不触发
  return el.scrollHeight - el.scrollTop - el.clientHeight <= (opts.thresholdPx ?? 64)
}

function isOutOfLayout(node: Element, height: number): boolean {
  if (height !== 0) return false
  const rect = node.getBoundingClientRect()
  return rect.height === 0 && rect.top === 0 && rect.bottom === 0
}

/**
 * 视口上方消息块高度变化监测（异步高度补偿）。
 * 跟随源返回 true（贴底阅读）时任何高度变化都直接贴底——图片、Markdown 等异步
 * 高度增长会把底部推远，仅靠渲染时点的一次性贴底无法覆盖；返回 false（上滚阅读）
 * 时只补偿「完全位于视口上方」块的高度变化，保持阅读位置。
 * jsdom 等无 ResizeObserver 的环境自动降级：仍可用 reportHeight 手动驱动。
 * 尺寸归零且左上角归零的块视为已脱离布局（节点被卸载），其高度变化不代表内容
 * 减少，一律不补偿，否则会把视口顶到顶部。
 */
export class AboveViewportHeightGuard {
  private el: HTMLElement | null = null
  private ro: ResizeObserver | null = null
  private heights = new WeakMap<Element, number>()
  private msgHeights = new Map<string, number>()
  private followSource: (() => boolean) | null = null

  attach(el: HTMLElement): void {
    this.destroy()
    this.el = el
    if (typeof ResizeObserver === 'undefined') return
    this.ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        if (entry.target === this.el) {
          this.pinBottom()
          continue
        }
        this.reportHeight(entry.target, entry.target.getBoundingClientRect().height)
      }
    })
    this.ro.observe(el)
    this.refresh()
  }

  /** 渲染后调用：观察新增的消息块，并为重建的节点重记基线。 */
  refresh(): void {
    const el = this.el
    if (!el) return
    el.querySelectorAll<HTMLElement>('[data-msg-id]').forEach((node) => {
      if (this.heights.has(node)) return
      const id = node.getAttribute('data-msg-id') ?? ''
      const known = id ? this.msgHeights.get(id) : undefined
      this.heights.set(node, known ?? node.getBoundingClientRect().height)
      this.ro?.observe(node)
    })
  }

  setFollowSource(fn: (() => boolean) | null): void {
    this.followSource = fn
  }

  destroy(): void {
    this.ro?.disconnect()
    this.ro = null
    this.heights = new WeakMap()
    this.msgHeights = new Map()
    this.el = null
    this.followSource = null
  }

  /** 上报某消息块的新高度：贴底跟随时直接贴底；否则仅当整块位于视口上方时补偿 scrollTop。 */
  reportHeight(node: Element, next: number): void {
    const el = this.el
    if (!el) return
    const prev = this.heights.get(node)
    this.heights.set(node, next)
    const id = node.getAttribute('data-msg-id') ?? ''
    if (isOutOfLayout(node, next)) {
      if (id) this.msgHeights.delete(id)
      return
    }
    if (id) this.msgHeights.set(id, next)
    if (this.following()) {
      this.pinBottom()
      return
    }
    if (prev == null) return
    const delta = next - prev
    if (delta === 0) return
    const rect = node.getBoundingClientRect()
    const containerTop = el.getBoundingClientRect().top
    if (rect.bottom <= containerTop + 1) el.scrollTop += delta
  }

  private following(): boolean {
    return this.followSource ? this.followSource() : false
  }

  private pinBottom(): void {
    const el = this.el
    if (!el || !this.following()) return
    if (el.scrollTop < el.scrollHeight) el.scrollTop = el.scrollHeight
  }
}
