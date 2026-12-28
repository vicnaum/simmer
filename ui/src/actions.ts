import { useStore } from './store'
import { get } from './stream'
import type { Session } from './types'
import type { Step } from './Step'

export type Trust = { cwd: string; ticket: string }
export type ResponseInfo = {
  picker?: unknown
  picker_open?: boolean
  seen?: string
  code?: string
  error?: string
  sid?: string
  fork?: string
  trust?: Trust
  trust_status?: string
  needs_confirm?: boolean
  cost?: number
  ctx?: number
  can_slim?: boolean
  wait_idle?: boolean
}
class Uncertain extends Error {}
class Lost extends Error {}
export class Rejection extends Error {
  constructor(
    public status: number,
    public body: ResponseInfo,
  ) {
    super(body.error || 'HTTP ' + status)
  }
}
const deadlines: Record<string, number> = {
  send: 120,
  command: 120,
  move: 180,
  archive: 120,
  'move-project': 240,
  'trust-workspace': 35,
  'send-status': 7,
  'draft-uploads': 10,
  'stop-edit': 180,
  'codex-config': 60,
  'outbox/now': 90,
  'outbox/retry': 90,
  'outbox/replace': 90,
  restart: 240,
  'continue-account': 900,
  slim: 240,
  rewind: 120,
  distill: 240,
}
/** Steps that stop, copy or start a session. They can take minutes, so the server keeps what became of each one. */
const steps = new Set(['slim', 'resume', 'restart', 'continue-account', 'fork', 'rewind', 'move', 'move-project', 'stop', 'archive'])
const SHOW_AFTER = 1500, ASK_EVERY = 2000, GIVE_UP = 60 * 60_000
type Outcome = { state: 'running' | 'done' | 'void' | 'interrupted'; status?: number; result?: ResponseInfo } & Partial<Step>
function show(sid: string, id: string, step?: Step) {
  useStore.setState((s) => {
    if (step ? s.steps[sid] && s.steps[sid]!.id !== id : s.steps[sid]?.id !== id) return s
    return { steps: { ...s.steps, [sid]: step } }
  })
}
const ask = (id: string) =>
  fetch('/api/step', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Sess-Token': useStore.getState().token },
    body: JSON.stringify({ id }),
    signal: AbortSignal.timeout(15000),
  }).then(async (r) => {
    const answer = await r.json()
    if (r.status === 403) useStore.setState({ token: (await get<{ token: string }>('/api/token')).token })
    if (!r.ok) throw Error(answer.error)
    return answer as Outcome
  })
/** The page lost the answer to a step or stopped waiting for it: ask until it is known how it ended. */
async function outcome(sid: string, id: string): Promise<{ status: number; result: ResponseInfo }> {
  const end = Date.now() + GIVE_UP
  while (Date.now() < end) {
    try {
      const step = await ask(id)
      if (step.state === 'done') return { status: step.status!, result: step.result! }
      if (step.state === 'void') throw new Lost('That didn’t reach Simmer, so nothing happened. You can try again.')
      if (step.state === 'interrupted')
        throw new Lost('Simmer was restarted in the middle of this. Check whether the session is still as you expect, then try again.')
      show(sid, id, step as Step)
    } catch (e) {
      if (e instanceof Lost) throw e
      const known = useStore.getState().steps[sid]
      if (known?.id === id) show(sid, id, { ...known, lost: true })
    }
    await delay(ASK_EVERY)
  }
  throw new Uncertain()
}
/** While a step runs, show what the server is doing. Returns the stop. */
function watch(sid: string, id: string) {
  let live = true
  void (async () => {
    await delay(SHOW_AFTER)
    while (live) {
      try {
        const { step } = await get<{ step: Step | null }>('/api/step?sid=' + encodeURIComponent(sid), AbortSignal.timeout(10000))
        if (live && step?.id === id) show(sid, id, step)
      } catch {}
      await delay(ASK_EVERY)
    }
  })()
  return () => {
    live = false
    show(sid, id)
  }
}
const adopted = new Set<string>()
/** A window opened or reloaded in the middle of a step: show it, and follow the session where it goes on. */
export function adopt(s: Session) {
  const { sid } = s
  void (async () => {
    try {
      const { step } = await get<{ step: Step | null }>('/api/step?sid=' + encodeURIComponent(sid), AbortSignal.timeout(10000))
      if (!step || adopted.has(step.id) || Object.values(useStore.getState().steps).some((x) => x?.id === step.id)) return
      adopted.add(step.id)
      show(sid, step.id, step)
      try {
        const { status, result } = await outcome(sid, step.id)
        if (status >= 400) notice(sid, result.error || 'It did not work.')
        else if (result.fork) follow(s, result.fork, useStore.getState().selected)
      } catch (e) {
        notice(sid, failure(e))
      } finally {
        show(sid, step.id)
      }
    } catch {}
  })()
}
export async function post<T = ResponseInfo>(action: string, body: object, retry = true): Promise<T> {
  let response: { status: number; ok: boolean }, result
  const sid = (body as { sid?: string }).sid
  const id = sid && steps.has(action) ? crypto.randomUUID() : ''
  const seen = id ? watch(sid!, id) : undefined
  try {
    ;({ response, result } = await request(action, body, sid || '', id))
  } finally {
    seen?.()
  }
  if (response.status === 403 && result.error === 'bad token' && retry) {
    const { token } = await get<{ token: string }>('/api/token')
    useStore.setState({ token })
    return post(action, body, false)
  }
  if (!response.ok) throw new Rejection(response.status, result)
  return result
}
async function request(action: string, body: object, sid: string, id: string) {
  let response: Response, result
  try {
    response = await fetch('/api/' + action, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Sess-Token': useStore.getState().token },
      body: JSON.stringify(id ? { ...body, step: id } : body),
      // Trim reads the whole conversation twice before anything wakes up.
      signal: AbortSignal.timeout(((body as { slim?: string; mode?: string }).slim === 'trim' || (body as { mode?: string }).mode === 'trim' ? 900 : deadlines[action] || 45) * 1000),
    })
    result = await response.json()
  } catch {
    if (!id) throw new Uncertain()
    const known = await outcome(sid, id)
    return { response: { status: known.status, ok: known.status < 400 }, result: known.result }
  }
  return { response, result }
}
export function notice(id: string, message: string) {
  useStore.setState((s) => ({
    notices: { ...s.notices, [id]: message },
    flash: message && s.selected !== id && s.data?.sessions[s.selected]?.sid !== id ? message : undefined,
  }))
}
let undoId = 0
export function undoNotice(title: string, message: string, undo: () => void | Promise<void>) {
  const id = ++undoId
  function remove() {
    useStore.setState((state) => ({ undo: state.undo.filter((item) => item.id !== id) }))
  }
  const timer = setTimeout(remove, 8000)
  useStore.setState((state) => ({
    undo: [...state.undo, {
      id, title, message,
      run() {
        clearTimeout(timer)
        remove()
        return undo()
      },
    }],
  }))
}
export function report(id: string, r: ResponseInfo) {
  if (r.picker || r.picker_open || r.seen === 'picker') {
    useStore.setState((s) => ({ picker: { ...s.picker, [id]: true } }))
    notice(id, 'Opened a slash-command picker.')
  }
  if (r.trust || r.trust_status) useStore.setState((s) => ({ trust: { ...s.trust, [id]: r.trust } }))
  if (r.trust_status) notice(id, r.trust_status)
}
export function failure(e: unknown) {
  return !(e instanceof Uncertain)
    ? e instanceof Error
      ? e.message
      : String(e)
    : 'Simmer did not answer in time. It may still be working on this: look at the session before you try again.'
}
export async function perform(id: string, key: string, work: () => Promise<void>) {
  if (useStore.getState().busy[key]) return
  useStore.setState((s) => ({ busy: { ...s.busy, [key]: true } }))
  notice(id, '')
  try {
    await work()
  } catch (e) {
    if (e instanceof Rejection) report(id, e.body)
    notice(id, failure(e))
  } finally {
    useStore.setState((s) => ({ busy: { ...s.busy, [key]: false } }))
  }
}
export function follow(s: Session, sid: string, selected: string) {
  if (sid === s.sid) return
  const state = useStore.getState()
  if (!state.data?.sessions[sid])
    useStore.setState({ known: { ...state.known, [sid]: { ...s, key: sid, sid, running: false } } })
  if (selected === state.selected && (selected === s.key || selected === s.sid))
    location.hash = encodeURIComponent(sid)
}
export const delay = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))
