import { useStore, resolve, load } from './store'
import { now } from './format'
import { get } from './stream'
import type { Session, Row } from './types'
import { ownText, taken, type AskMessage } from './questions'
import { uid, lease, restore, startUpload, type Attachment } from './drafts'
import { delay, follow, post, report, Rejection, type ResponseInfo } from './actions'

type Status =
  | 'waiting'
  | 'sending'
  | 'unconfirmed'
  | 'queued'
  | 'editing'
  | 'handed'
  | 'confirm'
  | 'failed'
  | 'delivered'
  | 'cancelled'
type Receipt = { after?: number; sent_at?: number; sid?: string }
export type RecordItem = {
  id: string
  text: string
  state: Status
  images?: string[]
  files?: string[]
  error?: string
  created?: number
  receipt?: Receipt
}
export type Item = RecordItem & {
  attachments: Attachment[]
  source?: string
  started?: number
  baseline?: number
  phase?: string
  quote?: ResponseInfo
  editing?: boolean
  body?: Body
  locked?: boolean
  /** the branch it was written to: that one can go on under a new session id */
  branch?: string
  /** the questions this message answers */
  asks?: AskMessage
}
type Result = ResponseInfo &
  Receipt & { item?: RecordItem; outbox_sid?: string; queued?: boolean; in_queue?: boolean; picker?: string }
type Body = {
  sid: string
  text: string
  client_id: string
  images: string[]
  files: string[]
  cmd?: string
  arg?: string
  asks?: AskMessage
}
const handed = new Map<string, number>()
/** A message is on its way to Claude, or only just arrived: the list may not say "busy" yet. */
export const inTransit = (sid: string) =>
  local(sid).some((i) => i.locked) || Date.now() - (handed.get(sid) || 0) < 6000
export function local(sid: string) {
  return useStore.getState().local[sid] || []
}
const prefix = 'sess.pending.'
type Saved = { sid: string; item: Item }
function durable(sid: string, item: Item) {
  if (typeof localStorage === 'undefined') return true
  try {
    const clean = {
      ...item,
      editing: false,
      locked: false,
      attachments: item.attachments.map(({ path, kind, name, error }) => ({
        path,
        kind,
        name,
        error: path ? error : 'Attach again',
      })),
    }
    localStorage.setItem(prefix + item.id, JSON.stringify({ sid, item: clean }))
    return true
  } catch {
    useStore.setState((st) => ({
      notices: {
        ...st.notices,
        [sid]: 'Could not save this message. Free some browser storage and try again.',
      },
    }))
    return false
  }
}
function put(sid: string, items: Item[], sync = true) {
  if (sync && typeof localStorage !== 'undefined') {
    const old = local(sid)
    for (const i of items) {
      if (old.includes(i) || i.source) continue
      if (!durable(sid, i) && !old.some((x) => x.id === i.id)) return false
    }
    for (const i of old)
      if (!i.source && !items.some((x) => x.id === i.id && !x.source)) localStorage.removeItem(prefix + i.id)
  }
  useStore.setState((s) => ({ local: { ...s.local, [sid]: items } }))
  lease(
    sid,
    sid,
    items.filter((i) => !i.source).flatMap((i) => i.attachments),
  )
  return true
}
export function update(sid: string, id: string, value?: Partial<Item>) {
  put(
    sid,
    local(sid).flatMap((i) => (i.id !== id ? [i] : value ? [{ ...i, ...value }] : [])),
  )
}
export function remote(source: string, item: RecordItem): Item {
  const refs = (paths: string[] = [], kind: Attachment['kind']) =>
    paths.map((path) => ({
      kind,
      path,
      name: kind === 'image' ? 'Image attachment' : path.split('/').pop() || path,
    }))
  return { ...item, source, attachments: [...refs(item.images, 'image'), ...refs(item.files, 'file')] }
}
export function promptText(i: Item) {
  return [
    i.text,
    i.attachments
      .filter((a) => a.kind === 'file' && a.path)
      .map((a) => (/\s/.test(a.path!) ? '"' + a.path + '"' : a.path))
      .join(' '),
  ]
    .filter(Boolean)
    .join('\n\n')
}
export function matches(row: Row, item: Item, sid: string) {
  if (row.k !== 'prompt' || !['sending', 'handed', 'delivered'].includes(item.state)) return false
  if (item.state === 'sending' && !item.started && !item.source) return false
  const after = item.receipt?.after,
    time = item.receipt?.sent_at ?? item.started ?? item.created
  if (after != null ? row.pos < after : row.pos <= (item.baseline ?? -1)) return false
  if (time && row.ts && new Date(row.ts).getTime() < time * 1000 - 2000) return false
  const images = item.attachments.filter((a) => a.kind === 'image' && a.path)
  if (images.length !== (Array.isArray(row.images) ? row.images.length : row.images || 0)) return false
  if (
    sid.startsWith('codex:') &&
    images.some((im, i) => !Array.isArray(row.images) || row.images[i].path !== im.path)
  )
    return false
  const normalize = (text: string) =>
    text
      .replace(/\[Image #\d+\]\s*/g, '')
      .trim()
      .replace(/\s+/g, ' ')
  const text = normalize(row.text),
    expected = normalize(promptText(item))
  const clipped = text.match(/^(.*) … \[[\d,]+ more characters\]$/)
  return same(text) === same(expected) || !!(clipped && same(expected).startsWith(same(clipped[1])))
}
export function reconcile(sid: string, rows: Row[], items: Item[], records: RecordItem[]) {
  const all = new Map(records.map((i) => [i.id, remote(sid, i)]))
  for (const item of items) all.set(item.id, item)
  const matched = new Map<number, Item>(),
    pending: Item[] = []
  for (const item of all.values()) {
    if (item.state === 'cancelled') continue
    const row = rows.find((r) => !matched.has(r.pos) && matches(r, item, sid))
    if (row) matched.set(row.pos, item)
    else if (item.state !== 'delivered') pending.push(item)
  }
  return { matched, pending }
}
async function check(body: Body) {
  for (let wait = 400; ; wait = Math.min(wait * 1.5, 3000)) {
    try {
      const result = await post<Result>('send-status', body)
      if (result.item && result.item.state !== 'sending') return result
    } catch (e) {
      if (e instanceof Rejection && e.status < 500 && e.status !== 403) throw e
    }
    await delay(wait)
  }
}
function accept(sid: string, id: string, r: Result) {
  const target = r.item?.receipt?.sid || r.sid || r.fork || r.outbox_sid || sid
  const old = local(sid).find((i) => i.id === id)
  update(sid, id)
  const item = r.item
    ? remote(r.outbox_sid || sid, r.item)
    : old && {
        ...old,
        state: (r.queued ? 'queued' : r.in_queue ? 'handed' : 'delivered') as Status,
        locked: false,
        phase: undefined,
        source: sid,
        body: undefined,
        receipt: r,
      }
  if (item && old?.asks) item.asks = old.asks
  if (r.item) taken(r.item, old?.asks)
  if (item) put(target, [...local(target).filter((i) => i.id !== item.id), item])
  if (item && ['delivered', 'handed'].includes(item.state)) handed.set(target, Date.now())
  report(target, r)
  return target
}
// A request overlay always wins until its response. Once the stream has
// caught up with a response it resumes ownership of that message.
useStore.subscribe((s, prev) => {
  if (s.outbox === prev.outbox) return
  for (const [sid, items] of Object.entries(s.local)) {
    if (!items.length) continue
    const next = items.filter((item) => {
      if (!item.source || item.locked) return true
      const current = s.outbox[item.source]?.find((x) => x.id === item.id)
      if (!current)
        return item.state !== 'cancelled' && !prev.outbox[item.source]?.some((x) => x.id === item.id)
      if (item.state === 'cancelled') return true
      if (item.state === 'handed' && current.state === 'queued') return true
      return item.state === current.state && item.text !== current.text
    })
    if (next.length !== items.length) put(sid, next)
  }
})
// A slim, a distill or an account change replaces the session behind a row. What was written to the old id and
// isn't on its way yet moves along, otherwise nobody would ever see it again.
const STALE = 600
export function rehome(state: ReturnType<typeof useStore.getState>) {
  if (!state.data) return
  for (const [sid, items] of Object.entries(state.local)) {
    const moving = items.filter((i) => !i.source && !i.locked && !i.editing && ['waiting', 'confirm', 'failed'].includes(i.state))
    for (const item of moving) {
      const key = item.branch || item.asks?.key
      const row = key && Object.hasOwn(state.data.sessions, key) ? state.data.sessions[key] : undefined
      if (!row || row.sid === sid) continue
      const old = item.state === 'failed' || now() - (item.created || 0) > STALE
      const moved: Item = {
        ...item,
        quote: undefined,
        body: undefined,
        started: undefined,
        baseline: undefined,
        state: old ? 'failed' : 'waiting',
        error: !old
          ? ''
          : (item.state === 'failed' && item.error) || 'Not sent: the session was replaced by a slimmed copy at that moment.',
      }
      put(sid, local(sid).filter((i) => i.id !== item.id))
      put(row.sid, [...local(row.sid).filter((i) => i.id !== item.id), moved])
      if (!old) void drain(row)
    }
  }
}
useStore.subscribe((s, prev) => {
  if (s.data !== prev.data) rehome(s)
})
function syncStored(id: string) {
  const saved = load<Saved | null>(prefix + id, null)
  for (const [sid, items] of Object.entries(useStore.getState().local)) {
    if (sid !== saved?.sid && items.some((i) => i.id === id && !i.source))
      put(
        sid,
        items.filter((i) => i.id !== id),
        false,
      )
  }
  if (!saved) return
  // The old page kept a plain list of messages under the same prefix. Anything unreadable must not stay: it broke
  // every live update of that session.
  if (!saved.sid || !saved.item?.id || !Array.isArray(saved.item.attachments)) {
    localStorage.removeItem(prefix + id)
    return
  }
  const { sid, item } = saved
  const current = local(sid)
  if (current.some((i) => i.id === id && (i.locked || i.editing))) return
  const items = current.filter((i) => i.id !== id)
  items.push(item)
  put(
    sid,
    items.sort((a, b) => (a.created || 0) - (b.created || 0)),
    false,
  )
}
export function recover() {
  try {
    // Migrate in-flight requests saved by the old page, without resending.
    for (const { body, expires } of JSON.parse(sessionStorage.getItem('sess.send-handoffs') || '[]')) {
      if (expires < Date.now() || localStorage.getItem(prefix + body.client_id)) continue
      durable(body.sid, {
        ...remote(body.sid, { ...body, id: body.client_id, state: 'unconfirmed' }),
        source: undefined,
        body,
      })
    }
    for (const key of Object.keys(localStorage))
      if (key.startsWith(prefix)) syncStored(key.slice(prefix.length))
    window.addEventListener('storage', (e) => {
      if (e.key?.startsWith(prefix)) syncStored(e.key.slice(prefix.length))
    })
    const unsubscribe = useStore.subscribe((state) => {
      if (!state.data) return
      unsubscribe()
      for (const sid of Object.keys(state.local)) {
        const s = resolve(state.data, sid)
        if (s) void drain(s)
      }
    })
  } catch {}
}
const sending = new Set<string>()
function request(sid: string, i: Item) {
  const paths = (kind: string) => i.attachments.filter((a) => a.kind === kind && a.path).map((a) => a.path!)
  return { sid, client_id: i.id, text: i.text.trim(), images: paths('image'), files: paths('file') }
}
export function enqueue(s: Session, text: string, attachments: Attachment[] = [], asks?: AskMessage) {
  if (!text.trim() && !attachments.length) return
  const id = uid()
  const item: Item = { text, attachments, id, state: 'waiting', branch: s.key, created: Date.now() / 1000, ...(asks && { asks }) }
  if (!put(s.sid, [...local(s.sid), item]))
    return false
  // A prior cold confirmation can hold the queue past upload completion.
  // Persist the finished path immediately so a reload keeps the attachment.
  for (const file of attachments) {
    void file.upload?.then(() => {
      const current = local(s.sid).find((item) => item.id === id)
      if (current?.state === 'waiting' && current.attachments.includes(file)) update(s.sid, id, {})
    })
  }
  void drain(s)
  return true
}
async function progress(sid: string, id: string) {
  while (local(sid).some((i) => i.id === id && i.locked && i.phase)) {
    try {
      const r = await get<{ phase?: string }>(
        '/api/send-progress?' + new URLSearchParams({ sid, client_id: id }),
      )
      if (r.phase && local(sid).some((i) => i.id === id && i.locked && i.phase))
        update(sid, id, { phase: r.phase })
    } catch {}
    await delay(500)
  }
}
export async function drain(session: Session, mode?: string, keep = 0) {
  const work = () => drainOwned(session, mode, keep)
  if (typeof navigator !== 'undefined' && navigator.locks)
    return navigator.locks.request('sess.send.' + session.sid, work)
  return work()
}
async function drainOwned(session: Session, mode?: string, keep = 0) {
  const { sid } = session
  const item = local(sid).find(
    (i) => ['waiting', 'confirm', 'sending', 'unconfirmed'].includes(i.state) && !i.source,
  )
  if (useStore.getState().busy['config:' + sid]) return
  if (!item || item.editing || sending.has(sid) || (item.state === 'confirm' && !mode)) return
  // The other window may have completed or cancelled this exact item
  // between the click and acquisition of the session lock.
  if (typeof localStorage !== 'undefined') {
    const current = load<Saved | null>(prefix + item.id, null)
    if (current?.sid !== sid || current.item.state !== item.state || current.item.text !== item.text) {
      syncStored(item.id)
      return
    }
  }
  sending.add(sid)
  const id = item.id,
    selected = useStore.getState().selected
  let next = session
  try {
    if (item.body) {
      update(sid, id, { state: 'unconfirmed', locked: true })
      try {
        accept(sid, id, await check(item.body))
      } catch (e) {
        update(sid, id, {
          state: 'failed',
          locked: false,
          body: undefined,
          error: e instanceof Error ? e.message : String(e),
        })
      }
      return
    }
    update(sid, id, { state: 'sending', error: '', locked: true })
    await Promise.all(item.attachments.map((a) => a.upload))
    if (item.attachments.some((a) => !a.path)) {
      update(sid, id, {
        state: 'failed',
        locked: false,
        error: 'An attachment failed. Retry or remove it in Edit.',
      })
      return
    }
    const state = useStore.getState()
    const s = resolve(state.data, sid) || session
    const slim = !mode || mode === 'asis' ? null : mode
    const cmd =
      s.cli !== 'codex' &&
      !item.attachments.length &&
      item.text.trim().match(/^\/compact(?:[ \t]+([^\n]+))?$/)
    const body = {
      ...request(sid, item),
      wake: !s.running,
      slim,
      keep,
      ...(item.asks ? { asks: item.asks } : {}),
      ...(cmd ? { cmd: 'compact', arg: cmd[1] || '' } : {}),
      ...(item.quote ? { confirm_cold: { sid, cost: item.quote.cost } } : {}),
    }
    update(sid, id, {
      started: now(),
      baseline: state.conversations[sid]?.rows.at(-1)?.pos ?? -1,
      phase: slim ? 'slimming' : undefined,
    })
    update(sid, id, { body })
    if (slim) void progress(sid, id)
    try {
      let r: Result
      try {
        r = await post<Result>(cmd ? 'command' : 'send', body)
      } catch (e) {
        if (e instanceof Rejection && e.status < 500) throw e
        update(sid, id, { state: 'unconfirmed', phase: undefined })
        r = await check(body)
      }
      if (!r.item && (r.picker || (s.cli !== 'codex' && /^\/[\w:-]+(?:[ \t]+[^\n]*)?$/.test(body.text))))
        update(sid, id)
      const target = accept(sid, id, r)
      if (target !== sid) {
        follow(s, target, selected)
        const pending = local(sid).filter((i) => i.state === 'waiting')
        put(
          sid,
          local(sid).filter((i) => i.state !== 'waiting'),
        )
        put(target, [...local(target), ...pending])
        void drain({ ...s, sid: target, running: true })
      } else next = { ...s, running: true }
    } catch (e) {
      const r = e instanceof Rejection ? (e.body as Result) : {}
      report(sid, r)
      if (r.item) accept(sid, id, r)
      else if ((r.needs_confirm && Number.isFinite(r.cost)) || (r.wait_idle && item.quote))
        update(sid, id, {
          state: 'confirm',
          locked: false,
          phase: undefined,
          quote: r.needs_confirm ? r : item.quote,
          error: r.error,
        })
      else
        update(sid, id, {
          state: 'failed',
          locked: false,
          phase: undefined,
          error: e instanceof Error ? e.message : String(e),
        })
    } finally {
      if (local(sid).some((i) => i.id === id && i.body)) update(sid, id, { body: undefined })
    }
  } finally {
    sending.delete(sid)
    if (
      local(next.sid).some((i) => !i.source && !i.editing && i.state === 'waiting') &&
      !local(next.sid).some((i) => i.state === 'confirm')
    )
      void drain(next)
  }
}
export async function change(s: Session, item: Item, action: string, text = item.text) {
  const { sid } = s,
    { id, source } = item
  // Cancelled answers go back to their question cards, only what was typed goes back into the message box.
  const putBack = () => {
    const text = item.asks || s.asks?.some((a) => a.message === id) ? ownText(item.text) : item.text
    if (text || item.attachments.length) restore(s, text, item.attachments)
  }
  if (!source) {
    if (action === 'cancel') {
      putBack()
      update(sid, id)
    }
    if (action === 'edit') update(sid, id, { text, editing: false })
    if (action === 'retry') {
      for (const a of item.attachments) if (!a.path && a.file && !a.upload) startUpload(s, a)
      update(sid, id, { state: 'waiting', editing: false })
    }
    void drain(s)
    return
  }
  put(sid, [...local(sid).filter((i) => i.id !== id), { ...item, locked: true }])
  try {
    let r: Result
    try {
      r = await post<Result>('outbox/' + action, { sid: source, id, text })
    } catch (e) {
      if ((e instanceof Rejection && e.status < 500) || !['retry', 'now', 'replace'].includes(action)) throw e
      update(sid, id, { state: 'unconfirmed', error: '' })
      r = await check(request(source, item))
    }
    if (r.item) accept(sid, id, r)
    else {
      if (action === 'cancel') putBack()
      update(sid, id, { state: 'cancelled', locked: false })
    }
  } catch (e) {
    update(sid, id)
    throw e
  }
}
// macOS file names spell "ü" as two characters, Claude records one.
const same = (text: string) => text.normalize('NFC')
