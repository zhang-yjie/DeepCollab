                                 
                                                        
                                                                          
import { createStore, useStore } from './createStore'
import { appendCardMessage } from './messages'

export type ReviewStatus = 'pending' | 'running' | 'pass' | 'fail'

export interface ReviewItem {
  target: string
  kind: 'plan' | 'deliverable'
  status: ReviewStatus
  verdict?: 'pass' | 'fail'
  issues: string[]
  suggestions: string[]
  ts: number
}

export interface ReviewsState {
  byTarget: Record<string, ReviewItem>
  order: string[]
}

export const reviewsStore = createStore<ReviewsState>({ byTarget: {}, order: [] })

function patch(target: string, p: Partial<ReviewItem>) {
  const s = reviewsStore.get()
  const prev = s.byTarget[target]
  if (!prev) return
  reviewsStore.set({ byTarget: { ...s.byTarget, [target]: { ...prev, ...p } } })
}

export function reviewEventToStore(ev: {
  type: string
  kind?: string
  target?: string
  verdict?: string
  issues?: string[]
  suggestions?: string[]
  ts?: number
  conversation_id?: string
}) {
  const s = reviewsStore.get()
  const kind = (ev.kind as ReviewItem['kind']) ?? 'plan'
  const target = ev.target ?? (kind === 'plan' ? 'plan' : 'deliverable')
  const ts = ev.ts ?? Date.now()
  const convId = ev.conversation_id ?? ''

  if (ev.type === 'anchor_request_review_start') {
    if (s.byTarget[target]) {
      patch(target, { status: 'running' })
    } else {
      reviewsStore.set({
        byTarget: {
          ...s.byTarget,
          [target]: { target, kind, status: 'running', issues: [], suggestions: [], ts },
        },
        order: [...s.order, target],
      })
    }
                                      
    if (convId) appendCardMessage(convId, 'review', target, `评审进行中：${target}`)
    return
  }
  if (ev.type === 'review_verdict') {
    if (!s.byTarget[target]) {
      reviewsStore.set({
        byTarget: {
          ...s.byTarget,
          [target]: { target, kind, status: 'pending', issues: [], suggestions: [], ts },
        },
        order: [...s.order, target],
      })
    }
    patch(target, {
      status: ev.verdict === 'pass' ? 'pass' : 'fail',
      verdict: ev.verdict === 'pass' ? 'pass' : 'fail',
      issues: ev.issues ?? [],
      suggestions: ev.suggestions ?? [],
    })
                                      
    if (convId) {
      appendCardMessage(convId, 'review', target, `评审结果：${ev.verdict === 'pass' ? '通过' : '不通过'}（${target}）`)
    }
  }
}

export function useReviews(): ReviewItem[] {
  return useStore(reviewsStore, (s) => s.order.map((t) => s.byTarget[t]))
}

               
export const REVIEW_STATUS_META: Record<ReviewStatus, { label: string; cls: string }> = {
  pending: { label: '未触发', cls: 'pending' },
  running: { label: '进行中', cls: 'running' },
  pass: { label: '通过', cls: 'pass' },
  fail: { label: '不通过', cls: 'fail' },
}
