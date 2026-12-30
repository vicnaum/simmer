import type { Step } from './Step'
import { create } from 'zustand'
import type { Snapshot, Patch, Delta, Conversation, Transcript, Session, Project } from './types'
import { groupFields, searchFields, type SessionFold } from './layout'
import { setPlanValues, syncTime } from './format'

export function load<T>(key: string, fallback: T): T {
  if (typeof window === 'undefined') return fallback
  try {
    return JSON.parse(localStorage.getItem(key) || 'null') ?? fallback
  } catch {
    return fallback
  }
}
export function save(key: string, value: unknown) {
  try {
    if (value === null) localStorage.removeItem(key)
    else localStorage.setItem(key, JSON.stringify(value))
  } catch {}
}
export type Preferences = {
  onlyWorking: boolean
  projectClosed: Record<string, boolean>
  sessionFolds: Record<string, SessionFold[]>
  allProjects: boolean
}
const saved = load<Partial<Preferences> & {
  filter?: string
  collapsed?: string[]
  inactiveCollapsed?: Record<string, boolean>
  arch?: boolean
}>('sess.ui', {})
const strings = (v?: string[]) => (Array.isArray(v) ? v.filter((x) => typeof x === 'string') : [])
const prefs: Preferences = {
  onlyWorking: saved.onlyWorking ?? saved.filter === 'working',
  projectClosed: saved.projectClosed ?? {
    ...saved.inactiveCollapsed,
    ...Object.fromEntries(strings(saved.collapsed).map((path) => [path, true])),
  },
  sessionFolds: saved.sessionFolds ?? {},
  allProjects: saved.allProjects ?? !!saved.arch,
}
export function preferences(changes: Partial<Preferences>, expansion = useStore.getState().expansion) {
  const prefs = { ...useStore.getState().prefs, ...changes }
  save('sess.ui', { ...load('sess.ui', {}), ...prefs })
  useStore.setState({ prefs, expansion })
}
type State = {
  flash?: string
  undo: { id: number; title: string; message: string; run: () => void | Promise<void> }[]
  context?: import('./controls').MenuState
  panel?: import('./controls').Panel
  newFolder?: string
  /** the short form: only a message, in the folder for quick sessions */
  newQuick?: boolean
  rename?: string
  slim: string
  planShown: Record<string, number>
  picker: Record<string, boolean>
  answered: Record<string, string>
  known: Record<string, Session>
  layoutApplied: number
  layoutRevision: number
  sidebar: import('./plan').SidebarPlan
  expansion: import('./plan').Expansion
  setup?: string
  rewinds: Record<string, boolean>
  distill: Record<string, import('./Distill').Distill>
  server?: Snapshot
  data?: Snapshot
  optimistic: { sessions?: Delta<Session>; projects?: Delta<Project> }
  outbox: Record<string, import('./delivery').RecordItem[]>
  local: Record<string, import('./delivery').Item[]>
  draftRevision: Record<string, number>
  conversions: Record<string, { progress?: string; error?: string } | undefined>
  notices: Record<string, string>
  busy: Record<string, boolean>
  /** what the server does with a session right now, by session ID */
  steps: Record<string, Step | undefined>
  trust: Record<string, import('./actions').Trust | undefined>
  cuts: Record<string, { pos: number }>
  rewind: Record<string, import('./Edit').Rewind | undefined>
  conversations: Record<string, Conversation>
  prefs: Preferences
  query: string
  projectFilter: string
  selected: string
  seen: Record<string, number>
  searchHit?: import('./search').SearchTarget
  error: string
  token: string
  drawer: boolean
}
export const useStore = create<State>(() => ({
  known: {},
  slim: '',
  planShown: {},
  picker: {},
  answered: {},
  layoutApplied: 0,
  layoutRevision: 0,
  sidebar: { groups: {}, badges: {} },
  expansion: { workers: {}, stopped: {} },
  distill: {},
  rewinds: {},
  optimistic: {},
  outbox: {},
  local: {},
  draftRevision: {},
  conversions: {},
  notices: {},
  undo: [],
  busy: {},
  steps: {},
  trust: {},
  cuts: load('sess.stop-edits', {}),
  rewind: {},
  conversations: {},
  prefs,
  query: '',
  projectFilter: '',
  selected: '',
  seen: load('sess.seen', {}),
  error: '',
  drawer: false,
  token:
    typeof document === 'undefined'
      ? ''
      : document.querySelector<HTMLMetaElement>('meta[name=sess-token]')?.content || '',
}))

function merge<T>(rows: Record<string, T>, changes?: Delta<T>) {
  if (!changes) return rows
  const next = { ...rows }
  for (const [key, fields] of Object.entries(changes)) {
    if (fields === null) delete next[key]
    else next[key] = { ...rows[key], ...fields }
  }
  return next
}
export function apply(data: Snapshot, patch: Patch): Snapshot {
  return {
    ...data,
    ...patch,
    sessions: merge(data.sessions, patch.sessions),
    projects: merge(data.projects, patch.projects),
  }
}
// Row text, prices and context changes do not affect the project tree.
// Search is the exception: it matches the full prompt and title.
function affectsSidebar(patch: Patch, query: string) {
  return !!(
    patch.order ||
    patch.dialogs ||
    Object.values(patch.projects || {}).some((p) => !p || Object.keys(p).some((key) => key !== 'api_cost')) ||
    Object.values(patch.sessions || {}).some(
      (fields) =>
        !fields ||
        groupFields.some((key) => key in fields) ||
        (query.trim() && searchFields.some((key) => key in fields)),
    )
  )
}
// EventSource sends a fresh list on navigation. Retain unchanged object identities.
function share<T>(previous: Record<string, T>, next: Record<string, T>) {
  for (const key of Object.keys(next)) {
    if (JSON.stringify(previous[key]) === JSON.stringify(next[key])) next[key] = previous[key]
  }
}
export function receive(event: 'snapshot' | 'patch', payload: Snapshot | Patch) {
  useStore.setState((state) => {
    if (event === 'snapshot') syncTime(payload.now!)
    const server = event === 'snapshot' ? (payload as Snapshot) : apply(state.server!, payload)
    if (event === 'snapshot' && state.server) {
      share(state.server.sessions, server.sessions)
      share(state.server.projects, server.projects)
    }
    setPlanValues(server.plan_value)
    // Prices are worked out while drawing, so a new plan value has to redraw every row.
    if (state.server && JSON.stringify(state.server.plan_value) !== JSON.stringify(server.plan_value)) {
      for (const rows of [server.sessions, server.projects] as Record<string, object>[])
        for (const key of Object.keys(rows)) rows[key] = { ...rows[key] }
    }
    const layoutRevision =
      state.layoutRevision + Number(event === 'snapshot' || affectsSidebar(payload, state.query))
    const data = display(server, state.optimistic)
    const outbox = event === 'snapshot' ? ({} as State['outbox']) : { ...state.outbox }
    for (const key of Object.keys(payload.sessions || {})) {
      if (
        event === 'patch' &&
        payload.sessions?.[key] &&
        !('outbox' in payload.sessions[key]!) &&
        !('sid' in payload.sessions[key]!)
      )
        continue
      const old = state.server?.sessions[key],
        row = server.sessions[key]
      if (old) delete outbox[old.sid]
      if (row?.outbox?.length) outbox[row.sid] = row.outbox
    }
    const previous = resolve(state.data, state.selected)
    const known =
      previous && !resolve(data, state.selected)
        ? { ...state.known, [state.selected]: previous }
        : state.known
    return { server, data, known, layoutRevision, outbox, error: '' }
  })
}
export function conversation(
  key: string,
  update: (value: Conversation | undefined) => Conversation | undefined,
) {
  useStore.setState((s) => {
    const value = update(s.conversations[key])
    return value ? { conversations: { ...s.conversations, [key]: value } } : s
  })
}
export function append(old: Conversation | undefined, part: Transcript | { error: string }): Conversation {
  const prior = old ?? { rows: [], start: null, end: null, generation: 0 }
  if (!('rows' in part) || part.error) return { ...prior, error: part.error }
  const reset = part.replace || prior.end == null
  return {
    ...prior,
    ...part,
    error: undefined,
    start: reset ? part.start : prior.start,
    rows: reset ? part.rows : part.rows.length ? prior.rows.concat(part.rows) : prior.rows,
    generation: prior.generation + Number(reset),
    earlier: reset ? false : prior.earlier,
    earlierError: reset ? undefined : prior.earlierError,
  }
}
export function resolve(data: Snapshot | undefined, key: string) {
  return key && data
    ? (Object.hasOwn(data.sessions, key) ? data.sessions[key] : undefined) ||
        Object.values(data.sessions).find((s) => s.sid === key)
    : undefined
}
export const needs = (row: Session, data: Snapshot) =>
  row.status === 'waiting' || data.dialogs.some((d) => d.sid === row.sid)

// Move just the affected branch on top of each new snapshot. Never retain
// old membership arrays while other sessions join or leave a project.
export function display(server: Snapshot, optimistic: State['optimistic']) {
  const data = apply(server, optimistic)
  for (const [key, edits] of Object.entries(optimistic.sessions || {})) {
    const to = edits?.cwd,
      from = server.sessions[key]?.cwd
    if (!to || !from || to === from || !data.projects[to] || !data.projects[from]) continue
    const source = data.projects[from],
      target = data.projects[to]
    data.projects = {
      ...data.projects,
      [from]: { ...source, sessions: source.sessions.filter((k) => k !== key) },
      [to]: { ...target, sessions: [key, ...target.sessions.filter((k) => k !== key)] },
    }
  }
  return data
}

/** Unfold the projects around a session, including the one its lead is listed in. */
export function reveal(session: Session) {
  const { data, prefs } = useStore.getState()
  const folders = new Set<string>()
  const seen = new Set<string>()
  for (let row: Session | undefined = session; row && !seen.has(row.key); row = data?.sessions[row.parent]) {
    seen.add(row.key)
    folders.add(row.cwd)
    if (row.role !== 'worker') break
  }
  const around = (path: string) => [...folders].some((cwd) => cwd === path || cwd.startsWith(path.replace(/\/$/, '') + '/'))
  const closed = Object.entries(prefs.projectClosed).filter(([path, shut]) => shut && around(path))
  if (closed.length)
    preferences({ projectClosed: { ...prefs.projectClosed, ...Object.fromEntries(closed.map(([path]) => [path, false])) } })
}
