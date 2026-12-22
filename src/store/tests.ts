                                  
                                           
                              
import { createStore, useStore } from './createStore'
import { appendCardMessage } from './messages'

export interface TestRow {
  name: string
  command: string
  pass: boolean
  output: string
}

export interface TestsState {
  rows: TestRow[]
}

export const testsStore = createStore<TestsState>({ rows: [] })

export function testResultToStore(ev: {
  type: string
  name?: string
  command?: string
  pass?: boolean
  output?: string
  conversation_id?: string
}) {
  if (ev.type !== 'test_result') return
  const s = testsStore.get()
                             
  const rows = [...s.rows]
  const idx = rows.findIndex((r) => r.name === ev.name)
  const row: TestRow = {
    name: ev.name ?? '',
    command: ev.command ?? '',
    pass: ev.pass ?? false,
    output: ev.output ?? '',
  }
  if (idx >= 0) rows[idx] = row
  else rows.push(row)
  testsStore.set({ rows })
                                             
  const convId = ev.conversation_id ?? ''
  if (convId) appendCardMessage(convId, 'test', row.name, `${row.pass ? '✓' : '✗'} ${row.name}`)
}

export function useTests(): TestRow[] {
  return useStore(testsStore, (s) => s.rows)
}
