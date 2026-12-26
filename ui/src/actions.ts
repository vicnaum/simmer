import { useStore } from './store'
import { get } from './stream'
import type { Session } from './types'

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
export async function post<T = ResponseInfo>(action: string, body: object, retry = true): Promise<T> {
  let response: Response, result
  try {
    response = await fetch('/api/' + action, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Sess-Token': useStore.getState().token },
      body: JSON.stringify(body),
      // Trim reads the whole conversation twice before anything wakes up.
      signal: AbortSignal.timeout(((body as { slim?: string; mode?: string }).slim === 'trim' || (body as { mode?: string }).mode === 'trim' ? 900 : deadlines[action] || 45) * 1000),
    })
    result = await response.json()
  } catch {
    throw new Uncertain()
  }
  if (response.status === 403 && result.error === 'bad token' && retry) {
    const { token } = await get<{ token: string }>('/api/token')
    useStore.setState({ token })
    return post(action, body, false)
  }
  if (!response.ok) throw new Rejection(response.status, result)
  return result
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
    : 'Checking… Connection interrupted. Verify the outcome before trying again.'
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
