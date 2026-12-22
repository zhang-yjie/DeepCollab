                                         
import type { TestRow } from '../store/tests'

export function TestResultRow({ row }: { row: TestRow }) {
  return (
    <div className={`test-row ${row.pass ? 'test-pass' : 'test-fail'}`}>
      <span className="t-mark">{row.pass ? '✓' : '✗'}</span>
      <span className="t-name">{row.name}</span>
      <span className="t-cmd">{row.command}</span>
    </div>
  )
}
