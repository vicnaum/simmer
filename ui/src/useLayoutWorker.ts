import { useLayoutEffect, useRef } from 'react'
import { now } from './format'
import { type Order, type LayoutInput, groupFields, searchFields } from './layout'
import type { Work } from './layout.worker'
import { resolve, useStore } from './store'
import { type PlanDelta, updatePlan } from './plan'

type State = ReturnType<typeof useStore.getState>
// Send a projection, never the full snapshot, drafts or outbox. Text is
// needed only while searching. Server state stays in Zustand.
export function projectInput(
  s: State,
  prev: State | undefined,
  order: Order | undefined,
  revision: number,
): Work {
  const { prefs, query, projectFilter, expansion, data } = s
  const before = prev?.data
  const settings = { prefs, query, projectFilter, expansion, order, selected: resolve(data, s.selected)?.key }
  const sessions: LayoutInput['sessions'] = {}
  const searching = !!query.trim()
  const fresh = !before || (searching && !prev?.query.trim())
  if (fresh || before.sessions !== data!.sessions) {
    for (const key in data!.sessions) {
      const row = data!.sessions[key]
      if (!fresh && row === before.sessions[key]) continue
      const subset = {} as LayoutInput['sessions'][string]
      for (const field of groupFields) (subset as Record<string, unknown>)[field] = row[field]
      if (searching) for (const field of searchFields) (subset as Record<string, unknown>)[field] = row[field]
      sessions[key] = subset
    }
  }
  const removed =
    before && before.sessions !== data!.sessions
      ? Object.keys(before.sessions).filter((k) => !data!.sessions[k])
      : []
  const work: Work = { settings, now: now(), sessions, removed, revision }
  if (before?.projects !== data!.projects) {
    work.projects = {}
    for (const key in data!.projects) {
      if (before?.projects[key] === data!.projects[key]) continue
      const { cwd, short, name, folder, last, starred, archived, sessions } = data!.projects[key]
      work.projects[key] = { cwd, short, name, folder, last, starred, archived, sessions }
    }
  }
  if (before && work.projects)
    work.removedProjects = Object.keys(before.projects).filter((k) => !data!.projects[k])
  if (before?.order !== data!.order) work.order = data!.order
  if (before?.dialogs !== data!.dialogs) work.dialogs = data!.dialogs.map(({ sid, id }) => ({ sid, id }))
  return work
}
export function useLayoutWorker(order: Order | undefined) {
  const frozen = useRef(order)
  const refresh = useRef<() => void>(() => {})
  useLayoutEffect(() => {
    const worker = new Worker(new URL('./layout.worker.ts', import.meta.url), { type: 'module' })
    let prev: State | undefined,
      revision = 0
    function send(s: State) {
      if (!s.data) return
      worker.postMessage(projectInput(s, prev, frozen.current, ++revision))
      prev = s
    }
    let pending = useStore.getState().sidebar
    refresh.current = () => send(useStore.getState())
    worker.onmessage = ({ data }: { data: { delta: PlanDelta; revision: number } }) => {
      const { delta } = data
      // Ordered deltas depend on their predecessors. Apply each exactly once.
      pending = updatePlan(pending, delta)
      // If typing or pointer entry overtook the response, only display the
      // newest plan. Keep intermediate changes for the subsequent delta.
      if (data.revision === revision) useStore.setState({ sidebar: pending, layoutApplied: data.revision })
    }
    worker.onerror = (e) => useStore.setState({ error: 'Sidebar: ' + e.message })
    refresh.current()
    const unsubscribe = useStore.subscribe((s, last) => {
      if (
        s.layoutRevision !== last.layoutRevision ||
        s.prefs !== last.prefs ||
        s.query !== last.query ||
        s.projectFilter !== last.projectFilter ||
        s.selected !== last.selected ||
        s.expansion !== last.expansion
      )
        send(s)
    })
    return () => {
      unsubscribe()
      worker.terminate()
    }
  }, [])
  useLayoutEffect(() => {
    if (frozen.current !== order) {
      frozen.current = order
      refresh.current()
    }
  }, [order])
}
