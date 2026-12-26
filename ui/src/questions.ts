import { create } from 'zustand'
import { useStore, load, save } from './store'
import { change, enqueue, remote, type Item, type RecordItem } from './delivery'
import { perform, post } from './actions'
import { leaveSearchHistory } from './controls'
import { now } from './format'
import type { Attachment } from './drafts'
import { answerParts } from './text'
import type { Session } from './types'

/** A question an agent put to the user in an <ask> block. The server finds them and keeps what became of them. */
export type AskText = { id: string; question: string; options: { label: string; note: string }[] }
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
export type Answer = { pick?: string; text?: string }
/** What a message with answers carries, so the server knows which questions it settles. */
export type AskMessage = { key: string; answers: Record<string, Answer>; notneeded: string[] }

const PREFIX = 'sess.asks.'
type Drafts = Record<string, Record<string, Answer>>
type State = {
  /** prepared answers: branch key -> question id */
  drafts: Drafts
  /** Done, Not needed, ... shown at once, until the server's own time stamp is newer */
  marks: Record<string, { status: Ask['status']; at: number }>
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
  if (asks) for (const id of Object.keys(asks.answers)) prepare(asks.key, id)
  else if (item.state !== 'failed')
    for (const s of Object.values(useStore.getState().data?.sessions || {}))
      for (const ask of s.asks || []) if (ask.message === item.id) prepare(s.key, ask.id)
}

const moving = (item: Item) => !['failed', 'cancelled'].includes(item.state)

/** A session's questions as the page shows them: the server's list, plus what was clicked or sent since. */
export function questions(s: Pick<Session, 'key' | 'asks'> | undefined, marks: State['marks'], local: Record<string, Item[]>): Ask[] {
  if (!s?.asks?.length) return []
  const sent = new Set(
    Object.values(local).flat().flatMap((i) =>
      i.asks?.key === s.key && moving(i) ? [...Object.keys(i.asks.answers), ...i.asks.notneeded] : []),
  )
  return s.asks.map((ask) => {
    const mark = marks[s.key + ' ' + ask.id]
    const now = mark && mark.at > ask.at ? { ...ask, status: mark.status, tell: mark.status === 'notneeded' } : ask
    if (!sent.has(ask.id)) return now
    return now.status === 'open' ? { ...now, status: 'answered' } : { ...now, tell: false }
  })
}
export const openCount = (s: Session | undefined, marks: State['marks'], local: Record<string, Item[]>) =>
  // Workers and agent-only sessions report to their lead, not to the user.
  !s || s.agent_only || s.role === 'worker' ? 0 : questions(s, marks, local).filter((a) => a.status === 'open').length

/** The prepared answer. One whose message failed or was cancelled comes back from the server's record. */
export function answerOf(ask: AskText & Partial<Ask>, drafts?: Record<string, Answer>): Answer {
  const a = drafts?.[ask.id] ?? (ask.status === 'open' ? ask.answer : undefined) ?? {}
  return a.pick && !ask.options.some((o) => o.label === a.pick) ? { text: a.text } : a
}
export const given = (a: Answer) => !!(a.pick || a.text?.trim())

const title = (question: string) => {
  const line = question.replace(/[*`]/g, '').replace(/"/g, "'").replace(/\s+/g, ' ').trim()
  return line.length > 90 ? line.slice(0, 89).trimEnd() + '…' : line
}
export function compose(answers: { ask: AskText; answer: Answer }[], notneeded: AskText[]) {
  return [
    ...answers.map(({ ask, answer }) => {
      const pick = answer.pick && answer.pick + (/[.!?]$/.test(answer.pick) ? '' : '.')
      return `Answer to "${title(ask.question)}" (${ask.id}): ${[pick, answer.text?.trim()].filter(Boolean).join(' ')}`
    }),
    ...notneeded.map((ask) => `Not needed: "${title(ask.question)}" (${ask.id})`),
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
      .filter((ask) => ask.status === 'open')
      .map((ask) => ({ ask, answer: answerOf(ask, drafts[s.key]) }))
      .filter(({ answer }) => given(answer)),
    notneeded: list.filter((ask) => ask.tell),
  }
}

/** Everything prepared goes in one message, the normal way: it queues, wakes the session and counts as the user's. */
export function sendAnswers(s: Session, box?: Box) {
  return perform(s.sid, 'asks:' + s.key, async () => {
    // An earlier try that failed still sits in the chat with a Retry: these answers replace it.
    const { local, outbox } = useStore.getState()
    const old = new Set(s.asks?.map((a) => a.message))
    const failed = [
      ...(local[s.sid] || []).filter((i) => i.asks?.key === s.key && i.state === 'failed'),
      ...(outbox[s.sid] || []).filter((i) => old.has(i.id) && i.state === 'failed').map((i) => remote(s.sid, i)),
    ]
    for (const item of new Map(failed.map((i) => [i.id, i])).values()) await change(s, item, 'cancel')
    const { ready, notneeded } = current(s)
    const typed = box?.read()
    if (!ready.length && !notneeded.length && !typed?.text.trim() && !typed?.attachments.length) return
    const sent = enqueue(s, [typed?.text.trim(), compose(ready, notneeded)].filter(Boolean).join('\n\n'), typed?.attachments, {
      key: s.key,
      answers: Object.fromEntries(ready.map(({ ask, answer }) => [ask.id, answer])),
      notneeded: notneeded.map((a) => a.id),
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

export function setStatus(s: Session, id: string, status: 'open' | 'done' | 'notneeded' | 'hidden') {
  const mark = s.key + ' ' + id
  return perform(s.sid, 'ask:' + mark, async () => {
    useAsks.setState((st) => ({ marks: { ...st.marks, [mark]: { status, at: now() } } }))
    try {
      await post('ask', { key: s.key, id, status })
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
