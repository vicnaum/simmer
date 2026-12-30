import { useStore, preferences, needs, resolve } from './store'
import { overlay } from './optimistic'
import { failure, notice, perform, post, report, undoNotice, Rejection, type ResponseInfo } from './actions'
import { get } from './stream'
import { now } from './format'
import type { SessionFold } from './layout'
import { drawer, href } from './common'
import type { Session, Project, Transcript } from './types'
export type Panel = {
  kind: 'move-project' | 'archive' | 'hold' | 'stick' | 'move' | 'stop' | 'notes' | 'fork' | 'restart' | 'continue-account'
  key: string
  target?: string
  account?: string
  /** Continue on …: the other account */
  destination?: string
  repair?: import('./Restart').Preview
  detach?: boolean
  risk?: string
}
export type MenuState = {
  x: number
  y: number
  session?: string
  project?: string
  dock?: boolean
}
export function panel(value?: Panel) {
  useStore.setState({ panel: value, context: undefined })
}
export function menu(e: React.MouseEvent, value: Omit<MenuState, 'x' | 'y'>) {
  e.preventDefault()
  e.stopPropagation()
  const rect = value.dock ? e.currentTarget.getBoundingClientRect() : undefined
  useStore.setState({ context: { ...value, x: rect?.left ?? e.clientX, y: rect?.bottom ?? e.clientY } })
}
export function open(s: Session, focus = false) {
  drawer(false, false)
  location.hash = href(s)
  if (focus && useStore.getState().selected === s.key) focusComposer(s.sid)
}
export function leaveSearchHistory(session?: Session) {
  const { searchHit, selected, data } = useStore.getState()
  if (!searchHit) return
  if (session && resolve(data, selected)?.key !== session.key) return
  const key = session?.key ?? searchHit.sid
  history.replaceState(null, '', session ? href(session) : '#' + encodeURIComponent(key))
  useStore.setState({ selected: key, searchHit: undefined })
}
// Where the New session form was opened from: Cancel goes back there.
let origin: { hash: string; selected: string; searchHit: ReturnType<typeof useStore.getState>['searchHit'] } | undefined
export function startNew(cwd?: string, quick = false) {
  const { newFolder, selected, searchHit } = useStore.getState()
  if (newFolder === undefined) origin = { hash: location.hash, selected, searchHit }
  history.replaceState(null, '', location.pathname + location.search)
  useStore.setState({
    selected: '',
    searchHit: undefined,
    drawer: false,
    newFolder: cwd ?? useStore.getState().data?.order[0] ?? '',
    newQuick: quick,
  })
}
export const startQuick = () => startNew(useStore.getState().data?.quick_folder || '~/Simmer', true)
export function closeNew() {
  history.replaceState(null, '', location.pathname + location.search + (origin?.hash || ''))
  useStore.setState({ selected: origin?.selected || '', searchHit: origin?.searchHit, newFolder: undefined })
}
export function toggleSessionFold(path: string, kind: SessionFold) {
  const { sessionFolds } = useStore.getState().prefs
  const open = sessionFolds[path] || []
  preferences({
    sessionFolds: {
      ...sessionFolds,
      [path]: open.includes(kind) ? open.filter((fold) => fold !== kind) : [...open, kind],
    },
  })
}
export function sessionAction(
  s: Session,
  action: string,
  body: object,
  session: Partial<Session>,
  key = action,
) {
  const op = key + ':' + s.key
  return perform(s.sid, op, async () => {
    const r = await overlay(op, [{ key: s.key, session }], () => post(action, body))
    report(s.sid, r)
  })
}
export function keep(s: Session) {
  return sessionAction(s, 'keep', { key: s.key, kept: !s.kept }, { kept: !s.kept })
}
export function relation(s: Session) {
  const role = s.role === 'worker' ? 'session' : 'worker'
  return sessionAction(s, 'relation', { key: s.key, role }, { role })
}
/** Show a session as a worker of another one (dropped onto it in the sidebar), or take it out again (lead = null). */
export async function adopt(s: Session, lead: Session | null) {
  const before = s.parent_chosen ? s.parent : null
  const change = (parent: string | null) =>
    sessionAction(s, 'parent', { key: s.key, parent },
      parent ? { parent, role: 'worker', parent_chosen: true } : { parent_chosen: false }, 'parent')
  await change(lead ? lead.key : null)
  if (lead) undoNotice(s.title, 'is now a worker of ' + lead.title, () => change(before))
}
// A spawn record can still nest the worker after clearing its manually chosen lead.
export function detach(s: Session) {
  return sessionAction(s, 'parent', { key: s.key, parent: null, standalone: true },
    { parent_chosen: false, role: 'session' })
}
export function projectAction(p: Project, change: Partial<Project>) {
  const key = Object.keys(change)[0] + ':' + p.cwd
  return perform(p.cwd, key, () =>
    overlay(key, [{ key: p.cwd, project: change }], async () => {
      await post('project', { cwd: p.cwd, ...change })
    }),
  )
}
export function rename(row: Session | Project, name: string) {
  const key = 'sid' in row ? row.key : row.cwd
  const op = 'rename:' + key
  return perform('sid' in row ? row.sid : key, op, async () => {
    const edit =
      'sid' in row
        ? { key, session: { title: name || row.orig_title || row.title } }
        : { key, project: { name: name || row.folder } }
    await overlay(op, [edit], () => post('rename', { ...('sid' in row ? { key } : { cwd: key }), name }))
  })
}
export function archiveWorkers(s: Session, sessions: Record<string, Session>) {
  return Object.values(sessions).filter((row) => row.parent === s.key && row.role === 'worker' && row.state !== 'done')
}
function currentSession(row: Session) {
  const s = useStore.getState().data?.sessions[row.key]
  if (s?.sid !== row.sid) throw new Error('This session changed. Open the current session to try again.')
  return s
}
async function lifecycleRisk(s: Session) {
  const state = useStore.getState()
  let activity = state.conversations[s.sid]?.activity
  let unknown = false
  if (s.running && s.cli === 'claude') {
    try {
      const row = await get<Transcript>(
        '/api/transcript?limit=1&sid=' + encodeURIComponent(s.sid),
        AbortSignal.timeout(3000),
      )
      activity = row.activity
      unknown = !activity
    } catch {
      unknown = true
    }
  }
  s = currentSession(s)
  const data = useStore.getState().data!
  const losses = []
  if (needs(s, data) || activity?.status === 'waiting') losses.push('the unanswered request')
  // Background work keeps a session "busy" after its answer has ended: that is no running turn.
  if (s.in_flight || activity?.in_flight || ((s.status === 'busy' || activity?.status === 'busy') && !activity?.turn_ended))
    losses.push('the current turn')
  if (s.status === 'shell') losses.push('the running shell')
  if (activity?.agents?.some((agent) => !agent.finished)) losses.push('running subagents')
  if (s.pending?.length || activity?.background_tasks || activity?.tasks?.length ||
      activity?.workflows?.some((flow) => !flow.ended && flow.finished < flow.total))
    losses.push('background tasks')
  if (losses.length) return 'Running work may be lost: ' + losses.join(', ') + '.'
  if (s.running && (unknown || s.status !== 'idle')) return 'Simmer could not verify that all work has stopped.'
  return ''
}
async function resumeWithoutPrompt(row: Session) {
  const s = currentSession(row)
  const r = await post('resume', { sid: s.sid })
  notice(s.sid, 'Resuming…')
  report(s.sid, r)
}
export function closeSession(row: Session, confirmed = false) {
  return perform(row.sid, 'life:' + row.key, async () => {
    const s = currentSession(row)
    if (!s.running || hasMove(s)) return
    const risk = confirmed ? '' : await lifecycleRisk(s)
    if (risk) {
      open(s)
      panel({ kind: 'stop', key: s.key, risk })
      return
    }
    const current = currentSession(s)
    if (!current.running || hasMove(current)) return
    const result = await post<ResponseInfo | string>('stop', { sid: s.sid })
    if (typeof result === 'string' && result.includes('still reports it loaded')) throw new Error(result)
    if (useStore.getState().panel?.key === s.key) panel()
    undoNotice(s.title, 'Closed', () =>
      perform(s.sid, 'life:' + s.key, () => resumeWithoutPrompt(s)),
    )
  })
}
function setArchived(s: Session, value: boolean, stop = false) {
  const op = 'archive:' + s.key
  return overlay(op, [{ key: s.key, session: { state: value ? 'done' : 'active' } }], () =>
    post<ResponseInfo & { stopped?: string }>('archive', {
      sid: s.sid,
      key: s.key,
      archive: value,
      stop,
    }),
  )
}
export function starInProject(s: Session) {
  if (s.state !== 'done') return s.kept ? undefined : keep(s)
  return perform(s.sid, 'archive:' + s.key, async () => {
    const current = currentSession(s)
    if (current.state === 'done') await setArchived(current, false)
    const active = currentSession(s)
    if (!active.kept) await keep(active)
  })
}
export function archive(row: Session, value: boolean, stop = false, workers: Session[] = []) {
  return perform(row.sid, 'archive:' + row.key, async () => {
    const s = currentSession(row)
    if ((s.state === 'done') === value) return
    const result = await setArchived(s, value, stop && s.running)
    if (useStore.getState().panel?.key === s.key) panel()
    if (!value) return

    const archived = [{ row: s, resume: s.running && !!result.stopped }]
    const errors: string[] = []
    for (const previous of workers) {
      try {
        const worker = currentSession(previous)
        if (worker.state === 'done' || worker.parent !== s.key || worker.role !== 'worker') continue
        const stopped = await setArchived(worker, true, stop && worker.running)
          .catch(async (error) => {
            // The old batch route archives a busy Claude worker without stopping it.
            // That fallback is safe only when the server definitively rejected a stop.
            if (!(error instanceof Rejection) || !stop || !worker.running || worker.cli !== 'claude') throw error
            return setArchived(currentSession(worker), true)
          })
        archived.push({ row: worker, resume: worker.running && !!stopped.stopped })
      } catch (error) {
        errors.push(previous.title + ': ' + failure(error))
      }
    }
    if (errors.length) notice(s.sid, errors.join(' · '))
    undoNotice(s.title, 'Archived', () =>
      perform(s.sid, 'archive:' + s.key, async () => {
        const failures: string[] = []
        for (const previous of archived) {
          try {
            const current = currentSession(previous.row)
            if (current.state === 'done') await setArchived(current, false)
            if (previous.resume) await resumeWithoutPrompt(previous.row)
          } catch (error) {
            failures.push(previous.row.title + ': ' + failure(error))
          }
        }
        if (failures.length) throw new Error(failures.join(' · '))
      }),
    )
  })
}
export async function askArchive(row: Session) {
  const state = useStore.getState()
  const s = state.data?.sessions[row.key]
  if (!s || s.sid !== row.sid) return
  if (s.state === 'done') return archive(s, false)
  return perform(s.sid, 'archive-check:' + s.key, async () => {
    const risk = await lifecycleRisk(s)
    const current = currentSession(s)
    if (!risk && !archiveWorkers(current, useStore.getState().data!.sessions).length)
      return archive(current, true, true)
    open(current)
    panel({ kind: 'archive', key: current.key, risk })
  })
}
export function parkNotes(s: Session) {
  return perform(s.sid, 'notes:' + s.key, async () => {
    const { card } = await get<{ card: string }>('/api/card?sid=' + encodeURIComponent(s.sid))
    if (useStore.getState().data?.sessions[s.key]?.sid === s.sid)
      panel({ kind: 'notes', key: s.key, target: card })
  })
}
export const canOpenTerminal = (s: Session) => s.cli === 'codex' || Boolean(s.job)
export const command = (s: Session) =>
  s.cli === 'codex' ? 'codex resume ' + s.sid.slice(6) : (s.account || 'a') === 'a' && s.job ? 'claude attach ' + s.job : ''
export const hasMove = (s: Session) => s.running && (s.cli === 'codex' ? s.codex_terminal : s.kind !== 'bg')
export const canHold = (s: Session) => s.cli === 'claude' && s.running && !s.stripped && s.warm_until > now()
export function terminal(s: Session) {
  return perform(s.sid, 'terminal:' + s.key, async () => {
    await post('open-terminal?days=' + (useStore.getState().data?.days ?? 3650), { sid: s.sid })
    notice(s.sid, 'Terminal opened')
  })
}
/** "Run in terminal" next to a command in Claude's answer or on a card: exactly the text shown there. */
export function runCommand(e: MouseEvent) {
  const button = (e.target as Element).closest?.<HTMLElement>('.run-command')
  const s = useStore.getState().data?.sessions[useStore.getState().selected]
  if (!button || !s || !button.closest('.ask, .msg.md')) return
  e.preventDefault()
  const command = button.dataset.run!
  void perform(s.sid, 'run-command:' + command, async () => {
    const { typed } = await post<{ typed?: boolean }>(
      'run-in-terminal?days=' + (useStore.getState().data?.days ?? 3650), { sid: s.sid, command })
    notice(s.sid, typed
      ? 'The command is in a new terminal window. Check it, then press Enter there to run it'
      : 'Running in a new terminal window')
  })
}
export function stick(s: Session, mode: boolean | 'when_warm' = !(s.stuck_warm || s.stick_waiting)) {
  const key = 'stick:' + s.key
  return perform(s.sid, key, async () => {
    const session = { stuck_warm: mode === true, stick_waiting: mode === 'when_warm' }
    const r = await overlay(key, [{ key: s.key, session }], async () => {
      const value = await post<{ needs_wake?: boolean }>('keepalive', { sid: s.sid, stick: mode })
      if (value.needs_wake) {
        session.stuck_warm = !!s.stuck_warm
        session.stick_waiting = !!s.stick_waiting
      }
      return value
    })
    if (r.needs_wake) panel({ kind: 'stick', key: s.key })
    else if (mode === 'when_warm') {
      panel()
      open(s, true)
    }
  })
}
export async function relocate(s: Session, cwd: string, standalone = false) {
  const { data, prefs } = useStore.getState()
  if (!data || !cwd || s.cwd === cwd) return
  const contains = (p: string) => cwd === p || cwd.startsWith(p.replace(/\/$/, '') + '/')
  preferences({
    projectClosed: {
      ...prefs.projectClosed,
      ...Object.fromEntries(data.order.filter(contains).map((path) => [path, false])),
    },
  })
  const target = data.projects[cwd],
    from = data.projects[s.cwd]
  const key = 'move-project:' + s.key
  await perform(s.sid, key, async () => {
    const r = await overlay(key, target && from ? [{ key: s.key, session: { cwd } }] : [], () =>
      post('move-project', { sid: s.sid, cwd }),
    )
    report(s.sid, r)
    if (standalone) await detach(s)
    panel()
  })
}
export function resume(row: Session) {
  const state = useStore.getState()
  const s = state.data?.sessions[row.key]
  if (
    !s ||
    s.sid !== row.sid ||
    s.running ||
    state.local[s.sid]?.some((i) => i.locked || i.state === 'confirm') ||
    state.busy['edit:' + s.sid]
  )
    return
  if (s.cli !== 'codex' && s.ctx >= 60000) {
    useStore.setState({ slim: s.sid })
    return
  }
  return perform(s.sid, 'resume:' + s.sid, async () => {
    notice(s.sid, 'starting…')
    await resumeWithoutPrompt(s)
  })
}

export function focusComposer(sid: string) {
  const input = document.querySelector<HTMLTextAreaElement>('#input')
  if (
    !input ||
    input.dataset.owner !== sid ||
    input.disabled ||
    input.readOnly ||
    document.querySelector('#ctxmenu,dialog[open],#rename-input') ||
    document.activeElement?.matches('#q,select,textarea,input')
  )
    return
  input.focus({ preventScroll: true })
}
/** The turn is over, but a background command or agent it started still runs. */
export const leftoverWork = (s: Session) =>
  s.cli === 'claude' &&
  s.running &&
  !s.in_flight &&
  (s.holders || 0) <= 1 &&
  (s.status === 'shell' || (s.status === 'idle' && !!s.pending?.length))
