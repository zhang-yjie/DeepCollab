                                                   
import { REVIEW_STATUS_META, type ReviewItem } from '../store/reviews'

export function ReviewCard({ rv }: { rv: ReviewItem }) {
  const meta = REVIEW_STATUS_META[rv.status]
  return (
    <div className="review-card">
      <div className="review-head">
        <span className="rv-kind">🔎 {rv.kind === 'plan' ? '计划评审' : '交付物评审'}</span>
        <span className="review-meta">{rv.target}</span>
        <span className={`verdict ${meta.cls}`}>
          {meta.label}
          {rv.status === 'pass' ? ' ✓' : rv.status === 'fail' ? ' ✗' : ''}
        </span>
      </div>
      {rv.status === 'fail' && rv.issues.length > 0 && (
        <ul className="issues">
          {rv.issues.map((iss, i) => (
            <li key={i}>{iss}</li>
          ))}
        </ul>
      )}
      {rv.suggestions.length > 0 && <div className="rv-sug">建议：{rv.suggestions.join('；')}</div>}
    </div>
  )
}
