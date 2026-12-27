import { create } from 'zustand'
import { useStore, load, save } from './store'
import { change, enqueue, remote, type Item, type RecordItem } from './delivery'
import { perform, post } from './actions'
import { leaveSearchHistory } from './controls'
import { now } from './format'
import type { Attachment } from './drafts'
import { answerParts } from './text'
import type { Session } from './types'

/** Cards found by the server. An absent kind means a question. */
export type Kind = 'ask' | 'todo' | 'decision' | 'report'
export type AskText = { kind?: Kind; state?: 'finished' | 'changed' | 'blocked'; id: string; question: string; options: { label: string; note: string }[] }
// Only internal keys carry the kind. Old question drafts and store keys stay valid.
export const cardKey = ({ kind, id }: AskText) => kind && kind !== 'ask' ? kind + ':' + id : id
export type Ask = AskText & {
  status: 'open' | 'answered' | 'done' | 'notneeded' | 'hidden'
  at: number
  ts: number
  sid: string
  pos: number
  answer?: Answer
  /** the outbox message its answer travels in */
  message?: string
  /** not needed, and the agent hasn't been told yet */
  tell?: boolean
}
export type Answer = { report_ts?: number; pick?: string; text?: string }
/** What a message with answers carries, so the server knows which questions it settles. */
export type AskMessage = { key: string; answers: Record<string, Answer>; notneeded: string[] }

const PREFIX = 'sess.asks.'
type Drafts = Record<string, Record<string, Answer>>
type State = {
  /** prepared answers: branch key -> question id */
  drafts: Drafts
  /** Done, Not needed, ... shown at once, until the server's own time stamp is newer */
  marks: Record<string, { status: Ask['status']; at: number; ts?: number }>
}
export const useAsks = create<State>(() => ({ drafts: {}, marks: {} }))
if (typeof window !== 'undefined' && typeof localStorage !== 'undefined') {
  const read = (key: string) =>
    useAsks.setState((s) => ({ drafts: { ...s.drafts, [key.slice(PREFIX.length)]: load(key, {}) } }))
  for (const key of Object.keys(localStorage)) if (key.startsWith(PREFIX)) read(key)
  window.addEventListener('storage', (e) => e.key?.startsWith(PREFIX) && read(e.key))
}

export function prepare(key: string, id: string, answer?: Answer) {
  const mine = { ...useAsks.getState().drafts[key] }
  if (answer) mine[id] = answer
  else delete mine[id]
  save(PREFIX + key, Object.keys(mine).length ? mine : null)
  useAsks.setState((s) => ({ drafts: { ...s.drafts, [key]: mine } }))
}

/** The server has this message, so its record holds the answers and gives them back if it fails. Drafts kept here
 *  would go out again with a later question of the same id. */
export function taken(item: RecordItem, asks?: AskMessage) {
  if (asks) for (const id of [...Object.keys(asks.answers), ...asks.notneeded]) prepare(asks.key, id)
  else if (item.state !== 'failed')
    for (const s of Object.values(useStore.getState().data?.sessions || {}))
      for (const ask of s.asks || []) if (ask.message === item.id) prepare(s.key, cardKey(ask))
}

const moving = (item: Item) => !['failed', 'cancelled'].includes(item.state)

/** A session's questions as the page shows them: the server's list, plus what was clicked or sent since. */
export function questions(s: Pick<Session, 'key' | 'asks'> | undefined, marks: State['marks'], local: Record<string, Item[]>): Ask[] {
  if (!s?.asks?.length) return []
  const sent = new Map<string, Item>()
  for (const item of Object.values(local).flat()) {
    if (item.asks?.key !== s.key || !moving(item)) continue
    for (const id of [...Object.keys(item.asks.answers), ...item.asks.notneeded]) sent.set(id, item)
  }
  return s.asks.map((ask) => {
    const mark = marks[s.key + ' ' + cardKey(ask)]
    const now = mark && (mark.ts == null || mark.ts === ask.ts) && mark.at > ask.at ? { ...ask, status: mark.status, tell: mark.status === 'notneeded' } : ask
    const item = sent.get(cardKey(ask))
    const reportTs = item?.asks?.answers[cardKey(ask)]?.report_ts
    if (reportTs != null && reportTs !== ask.ts) return now
    // A handed message may linger locally until the next stream update after Reopen.
    if (!item || (item.source && mark?.status === 'open' && item.created != null && mark.at > item.created)) return now
    return now.status === 'open' || now.kind === 'report' ? { ...now, status: 'answered', answer: item.asks?.answers[cardKey(ask)] } : { ...now, tell: false }
  })
}
export const openCount = (s: Session | undefined, marks: State['marks'], local: Record<string, Item[]>, kind?: 'todo' | 'ask') =>
  // Workers and agent-only sessions report to their lead, not to the user.
  !s || s.agent_only || s.role === 'worker' ? 0 : questions(s, marks, local).filter((a) =>
    a.status === 'open' && a.kind !== 'decision' && a.kind !== 'report' && (!kind || (a.kind || 'ask') === kind)).length

/** The prepared answer. One whose message failed or was cancelled comes back from the server's record. */
export function answerOf(ask: AskText & Partial<Ask>, drafts?: Record<string, Answer>): Answer {
  const a = drafts?.[cardKey(ask)] ?? (ask.status === 'open' ? ask.answer : undefined) ?? {}
  if (a.report_ts != null && a.report_ts !== ask.ts) return {}
  return ask.kind !== 'todo' && a.pick && !ask.options.some((o) => o.label === a.pick) ? { text: a.text } : a
}
export const given = (a: Answer) => !!(a.pick || a.text?.trim())
/** Answered but not sent. A comment on a to-do is no answer: the to-do itself is still open. */
export const prepared = (ask: Ask, drafts?: Record<string, Answer>) =>
  ask.status === 'open' && ask.kind !== 'todo' && given(answerOf(ask, drafts))

const title = (question: string) => {
  const line = question.replace(/[*`]/g, '').replace(/"/g, "'").replace(/\s+/g, ' ').trim()
  return line.length > 90 ? line.slice(0, 89).trimEnd() + '…' : line
}
export function compose(answers: { ask: AskText; answer: Answer }[], notneeded: { ask: AskText; comment?: string }[]) {
  return [
    ...answers.map(({ ask, answer }) => {
      const ref = `"${title(ask.question.split('\n')[0])}" (${ask.id})`
      const comment = answer.text?.trim()
      if (ask.kind === 'todo') return `${answer.pick || 'Done'}: ${ref}${comment ? ': ' + comment : ''}`
      if (ask.kind === 'report') return `About your report ${ref}: ${comment}`
      if (ask.kind === 'decision') return `Challenged your decision ${ref}: ${comment}`
      const pick = answer.pick && answer.pick + (/[.!?]$/.test(answer.pick) ? '' : '.')
      return `Answer to "${title(ask.question)}" (${ask.id}): ${[pick, answer.text?.trim()].filter(Boolean).join(' ')}`
    }),
    ...notneeded.map(({ ask, comment }) => `Not needed: "${title(ask.question)}" (${ask.id})${comment ? ': ' + comment : ''}`),
  ].join('\n\n')
}

/** What the user typed himself in a message that also carries answers: it stands before them. */
export function ownText(text: string) {
  return answerParts(text).own
}
/** The message box, for answers that go along with what is typed there. */
type Box = { read: () => { text: string; attachments: Attachment[] }; sent: () => void }

export function current(s: Session) {
  const { marks, drafts } = useAsks.getState()
  const list = questions(s, marks, useStore.getState().local)
  return {
    ready: list
      .filter((ask) => (ask.status === 'open' && ask.kind !== 'todo') || (ask.kind === 'report' && ask.status === 'done'))
      .map((ask) => ({ ask, answer: answerOf(ask, drafts[s.key]) }))
      .filter(({ answer }) => given(answer)),
    notneeded: list.filter((ask) => ask.tell).map((ask) => ({ ask, comment: drafts[s.key]?.[cardKey(ask)]?.text?.trim() })),
  }
}

/** Everything prepared goes in one message, the normal way: it queues, wakes the session and counts as the user's. */
export function sendAnswers(s: Session, box?: Box, todo?: { ask: Ask; answer: Answer }) {
  return perform(s.sid, 'asks:' + s.key, async () => {
    // An earlier try that failed still sits in the chat with a Retry: these answers replace it.
    const { local, outbox } = useStore.getState()
    // A todo click sends just that action, never an unfinished answer or another comment.
    const list = questions(s, useAsks.getState().marks, local)
    const ids = new Set(list.filter((a) => todo ? cardKey(a) === cardKey(todo.ask) && a.status === 'open' : a.kind !== 'todo').map(cardKey))
    if (todo && !ids.size) return
    const old = new Set(list.filter((a) => ids.has(cardKey(a))).map((a) => a.message))
    const failed = [
      ...(local[s.sid] || []).filter((i) => i.asks?.key === s.key && i.state === 'failed' &&
        [...Object.keys(i.asks.answers), ...i.asks.notneeded].some((id) => ids.has(id))),
      ...(outbox[s.sid] || []).filter((i) => old.has(i.id) && i.state === 'failed').map((i) => remote(s.sid, i)),
    ]
    for (const item of new Map(failed.map((i) => [i.id, i])).values()) await change(s, item, 'cancel')
    const { ready, notneeded } = todo ? { ready: [todo], notneeded: [] } : current(s)
    const typed = box?.read()
    if (!ready.length && !notneeded.length && !typed?.text.trim() && !typed?.attachments.length) return
    const sent = enqueue(s, [typed?.text.trim(), compose(ready, notneeded)].filter(Boolean).join('\n\n'), typed?.attachments, {
      key: s.key,
      answers: Object.fromEntries(ready.map(({ ask, answer }) => [cardKey(ask), answer])),
      notneeded: notneeded.map(({ ask }) => ask.id),
    })
    if (!sent) return
    box?.sent()
    leaveSearchHistory(s)
    requestAnimationFrame(() => {
      const pane = document.querySelector('.conv')
      if (pane) pane.scrollTop = pane.scrollHeight
    })
  })
}

export function setStatus(s: Session, id: string, status: 'open' | 'done' | 'notneeded' | 'hidden', ts?: number) {
  const mark = s.key + ' ' + id
  return perform(s.sid, 'ask:' + mark, async () => {
    useAsks.setState((st) => ({ marks: { ...st.marks, [mark]: { status, at: now(), ts } } }))
    try {
      await post('ask', { key: s.key, id, status, expected_ts: ts })
    } catch (e) {
      useAsks.setState((st) => {
        const marks = { ...st.marks }
        delete marks[mark]
        return { marks }
      })
      throw e
    }
  })
}
