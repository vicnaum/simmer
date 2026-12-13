import { display, useStore } from './store'
import type { Session, Project } from './types'
type State = ReturnType<typeof useStore.getState>
type Edit = { key: string; session: Partial<Session> } | { key: string; project: Partial<Project> }
type Operation = { edits: Edit[]; settled: boolean }
const operations = new Map<string, Operation>()
function redraw() {
  const optimistic: State['optimistic'] = {}
  for (const { edits } of operations.values())
    for (const edit of edits) {
      if ('session' in edit) {
        const rows = (optimistic.sessions ??= {})
        rows[edit.key] = { ...rows[edit.key], ...edit.session }
      } else {
        const rows = (optimistic.projects ??= {})
        rows[edit.key] = { ...rows[edit.key], ...edit.project }
      }
    }
  useStore.setState((s) => ({
    optimistic,
    data: s.server && display(s.server, optimistic),
    layoutRevision: s.layoutRevision + 1,
  }))
}
function confirmed(op: Operation) {
  const { server } = useStore.getState()
  return op.edits.every((edit) => {
    const row = 'session' in edit ? server?.sessions[edit.key] : server?.projects[edit.key]
    if (!row) return true
    return Object.entries('session' in edit ? edit.session : edit.project).every(([key, v]) => {
      const actual = (row as Record<string, unknown>)[key]
      if ((actual ?? null) === (v ?? null)) return true
      if (key === 'pending_model' && 'model_name' in row) return !actual && row.model_name === v
      if (key === 'pending_effort' && 'effort' in row) return !actual && row.effort === v
      return false
    })
  })
}
useStore.subscribe((s, last) => {
  if (s.server === last.server) return
  let changed = false
  for (const [key, op] of operations)
    if (op.settled && confirmed(op)) {
      operations.delete(key)
      changed = true
    }
  if (changed) redraw()
})
export async function overlay<T>(key: string, edits: Edit[], work: () => Promise<T>) {
  const previous = operations.get(key)
  const op = { edits, settled: false }
  operations.set(key, op)
  redraw()
  try {
    const result = await work()
    op.settled = true
    if (operations.get(key) === op) {
      if (confirmed(op)) operations.delete(key)
      else
        setTimeout(() => {
          if (operations.get(key) === op) {
            operations.delete(key)
            redraw()
          }
        }, 15000)
    }
    return result
  } catch (e) {
    if (operations.get(key) === op) {
      if (previous && !confirmed(previous)) operations.set(key, previous)
      else operations.delete(key)
    }
    throw e
  } finally {
    redraw()
  }
}
