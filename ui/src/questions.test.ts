import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { isFolded } from './Asks'
import { change, drain, enqueue, local } from './delivery'
import { answerOf, compose, current, openCount, prepare, prepared, questions, sendAnswers, setStatus, useAsks, type Ask } from './questions'
import { draft } from './drafts'
import { useStore } from './store'
import type { Session } from './types'

const ask = (id: string, extra: Partial<Ask> = {}): Ask => ({
  id, question: `Which "${id}"?`, options: [{ label: 'Yes', note: 'now' }, { label: 'No', note: '' }],
  status: 'open', at: 1, ts: 1, sid: 'sid', pos: 5, ...extra,
})
const session = (...asks: Ask[]) =>
  ({ sid: 'sid', key: 'branch', running: true, kind: 'bg', cli: 'claude', asks }) as Session
const shown = (s: Session) =>
  Object.fromEntries(questions(s, useAsks.getState().marks, useStore.getState().local).map((a) => [a.id, a.status]))
const bodies = (fetch: ReturnType<typeof vi.fn>, path: string) =>
  fetch.mock.calls.filter(([url]) => url === '/api/' + path).map(([, init]) => JSON.parse(String(init.body)))

beforeEach(() => {
  const items = new Map<string, string>()
  vi.stubGlobal('window', globalThis)
  vi.stubGlobal('requestAnimationFrame', () => 0)
  vi.stubGlobal('localStorage', {
    getItem: (k: string) => items.get(k) ?? null,
    setItem: (k: string, v: string) => items.set(k, v),
    removeItem: (k: string) => items.delete(k),
  })
})
afterEach(() => {
  vi.unstubAllGlobals()
  useStore.setState(useStore.getInitialState(), true)
  useAsks.setState({ drafts: {}, marks: {} })
})

test('one paragraph per question, in the agreed form', () => {
  expect(
    compose(
      [
        { ask: ask('a'), answer: { pick: 'Yes', text: ' soon ' } },
        { ask: ask('b'), answer: { text: 'neither' } },
        { ask: ask('c'), answer: { pick: 'No' } },
      ],
      [{ ask: ask('d') }],
    ),
  ).toBe(
    `Answer to "Which 'a'?" (a): Yes. soon\n\nAnswer to "Which 'b'?" (b): neither\n\nAnswer to "Which 'c'?" (c): No.\n\nNot needed: "Which 'd'?" (d)`,
  )
  expect(compose([{ ask: { ...ask('a'), question: 'long '.repeat(50) }, answer: { pick: 'No' } }], [])).toMatch(/^Answer to "[long ]{80,89}…" \(a\): No\.$/)
})

test('all prepared answers go in one message, once', async () => {
  const s = session(ask('a'), ask('b'), ask('c'), ask('d', { status: 'notneeded', tell: true }))
  let release = (_: Response) => {}
  const fetch = vi.fn((_: string, _init: RequestInit) => new Promise<Response>((done) => (release = done)))
  vi.stubGlobal('fetch', fetch)
  prepare('branch', 'a', { pick: 'Yes' })
  prepare('branch', 'b', { text: 'mine' })
  prepare('branch', 'c', { text: '  ' })
  await Promise.all([sendAnswers(s), sendAnswers(s)])
  await sendAnswers(s)
  await vi.waitFor(() => expect(fetch).toHaveBeenCalled())
  const [body, ...more] = bodies(fetch, 'send')
  expect(more).toEqual([])
  expect(body.asks).toEqual({ key: 'branch', answers: { a: { pick: 'Yes' }, b: { text: 'mine' } }, notneeded: ['d'] })
  expect(body.text.split('\n\n')).toHaveLength(3)
  expect(shown(s)).toEqual({ a: 'answered', b: 'answered', c: 'open', d: 'notneeded' })
  release(Response.json({ item: { id: body.client_id, text: body.text, state: 'handed' }, outbox_sid: 'sid' }))
  await vi.waitFor(() => expect(local('sid')[0].source).toBe('sid'))
  expect(shown(s).a).toBe('answered') // still, before the server's list has caught up
})

test('answers go along with what is typed, and only the typed part comes back to the box', async () => {
  const s = session(ask('a'), ask('b'))
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ error: 'no' }, { status: 500 })))
  prepare('branch', 'a', { pick: 'Yes' })
  const d = draft(s)
  Object.assign(d, { text: 'And check the logs.\n\nThanks' })
  await sendAnswers(s, { read: () => d, sent: () => Object.assign(d, { text: '' }) })
  const [item] = local('sid')
  expect(item.text).toBe(`And check the logs.\n\nThanks\n\nAnswer to "Which 'a'?" (a): Yes.`)
  expect(item.asks?.answers).toEqual({ a: { pick: 'Yes' } })
  await change(s, local('sid')[0], 'cancel')
  expect(d.text).toBe('And check the logs.\n\nThanks')
  expect(shown(s)).toEqual({ a: 'open', b: 'open' })
  expect(current(s).ready.map((r) => r.ask.id)).toEqual(['a'])
  d.text = ''
})

test('a delivered answer is not prepared again for a later question, with its session off screen', async () => {
  const s = session(ask('a'), ask('b'))
  vi.stubGlobal('fetch', vi.fn(async (_: string, init: RequestInit) => {
    const { client_id: id, text } = JSON.parse(String(init.body))
    return Response.json({ item: { id, text, state: 'delivered' }, outbox_sid: 'sid' })
  }))
  prepare('branch', 'a', { pick: 'Yes' })
  await sendAnswers(s)
  await vi.waitFor(() => expect(local('sid')[0]?.source).toBe('sid'))
  useStore.setState({ local: {} }) // the list has caught up
  prepare('branch', 'b', { pick: 'No' })
  const again = session(ask('a', { question: 'Delete the ONLY copy?', at: 9, ts: 9 }), ask('b'))
  expect(current(again).ready.map((r) => r.ask.id)).toEqual(['b'])
  expect(localStorage.getItem('sess.asks.branch')).toBe('{"b":{"pick":"No"}}')
})

test('a refused send gives the answers back, and sending again replaces the failed message', async () => {
  const s = session(ask('a'))
  const fetch = vi.fn(async (_: string, _init: RequestInit) => Response.json({ error: 'no' }, { status: 400 }))
  vi.stubGlobal('fetch', fetch)
  prepare('branch', 'a', { pick: 'Yes' })
  await sendAnswers(s)
  await vi.waitFor(() => expect(local('sid')[0]?.state).toBe('failed'))
  expect(shown(s).a).toBe('open')
  expect(answerOf(s.asks![0], useAsks.getState().drafts.branch)).toEqual({ pick: 'Yes' })
  await sendAnswers(s)
  await vi.waitFor(() => expect(bodies(fetch, 'send')).toHaveLength(2))
  expect(local('sid')).toHaveLength(1)
  expect(draft(s).text).toBe('')
})

test('a cancelled message puts its answers back on the cards, not in the message box', async () => {
  const s = session(ask('a'))
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ error: 'x', needs_confirm: true, cost: 1 }, { status: 409 })))
  prepare('branch', 'a', { text: 'mine' })
  await sendAnswers(s)
  await vi.waitFor(() => expect(local('sid')[0]?.state).toBe('confirm'))
  expect(shown(s).a).toBe('answered')
  await change(s, local('sid')[0], 'cancel')
  expect([shown(s).a, useAsks.getState().drafts.branch.a, draft(s).text]).toEqual(['open', { text: 'mine' }, ''])
  // One the server holds: its record says which message carried the answer.
  const held = session(ask('a', { status: 'answered', message: 'm' }))
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ ok: true, item: null })))
  await change(held, { id: 'm', text: 'Answer to "Which one?" (a): Yes.', state: 'queued', source: 'sid', attachments: [] }, 'cancel')
  expect(draft(held).text).toBe('')
  enqueue(s, '')
  void drain(s)
})

test('not needed alone can be told, and undoing it leaves nothing to tell', async () => {
  const s = session(ask('a'))
  const fetch = vi.fn(async (_: string, _init: RequestInit) => Response.json({ ok: true }))
  vi.stubGlobal('fetch', fetch)
  await setStatus(s, 'a', 'notneeded')
  expect(current(s).notneeded.map(({ ask }) => ask.id)).toEqual(['a'])
  await new Promise((done) => setTimeout(done, 5))
  await setStatus(s, 'a', 'hidden')
  expect(current(s).notneeded).toEqual([])
  await new Promise((done) => setTimeout(done, 5))
  await setStatus(s, 'a', 'notneeded')
  await sendAnswers(s)
  await vi.waitFor(() => expect(bodies(fetch, 'send')).toHaveLength(1))
  expect(bodies(fetch, 'send')[0]).toMatchObject({ text: `Not needed: "Which 'a'?" (a)`, asks: { answers: {}, notneeded: ['a'] } })
})

test('not needed on a question takes the comment along, and it does not come back with a later question', async () => {
  const s = session(ask('a', { status: 'notneeded', tell: true }))
  prepare(s.key, 'a', { pick: 'Yes', text: ' We dropped that. ' })
  const fetch = vi.fn(async (_: string, _init: RequestInit) => Response.json({ item: { id: 'm', text: '', state: 'handed', created: 1 }, outbox_sid: 'sid' }))
  vi.stubGlobal('fetch', fetch)
  await sendAnswers(s)
  await vi.waitFor(() => expect(bodies(fetch, 'send')).toHaveLength(1))
  expect(bodies(fetch, 'send')[0]).toMatchObject({ text: `Not needed: "Which 'a'?" (a): We dropped that.`, asks: { answers: {}, notneeded: ['a'] } })
  await vi.waitFor(() => expect(useAsks.getState().drafts[s.key]?.a).toBeUndefined())
})

test('an answer that came back is prepared again, unless changed or no longer an option', () => {
  const back = ask('a', { answer: { pick: 'Yes', text: 't' } })
  expect(answerOf(back)).toEqual({ pick: 'Yes', text: 't' })
  expect(answerOf(back, { a: {} })).toEqual({})
  expect(answerOf({ ...back, options: [] })).toEqual({ text: 't' })
  expect(answerOf({ ...back, status: 'answered' })).toEqual({})
})

test('a click shows at once and is undone when the server refuses', async () => {
  const s = session(ask('a'))
  let status = 200
  vi.stubGlobal('fetch', vi.fn(async () => Response.json(status === 200 ? { ok: true } : { error: 'gone' }, { status })))
  await setStatus(s, 'a', 'hidden')
  expect(shown(s).a).toBe('hidden')
  expect(shown(session(ask('a', { at: Date.now() / 1000 + 60 }))).a).toBe('open') // asked anew since
  status = 400
  await setStatus(s, 'a', 'done')
  expect(shown(s).a).toBe('open')
})

test('only sessions you talk to are counted', () => {
  const s = session(ask('a'), ask('b', { status: 'done' }))
  expect(openCount(s, {}, {})).toBe(1)
  expect(openCount({ ...s, role: 'worker' }, {}, {})).toBe(0)
  expect(openCount({ ...s, agent_only: true }, {}, {})).toBe(0)
  expect(openCount({ ...s, asks: null }, {}, {})).toBe(0)
})

test('one id across kinds, a todo click sends only that action and leaves the other drafts ready', async () => {
  const todo = ask('db', { kind: 'todo', question: 'Sign in.\n- Open the site', options: [] })
  const decision = ask('db', { kind: 'decision', question: 'Use SQL.\n- Because: speed', options: [] })
  const s = session(ask('db'), todo, decision)
  expect(openCount(s, {}, {})).toBe(2)
  expect(openCount(s, {}, {}, 'todo')).toBe(1)
  vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})))
  prepare(s.key, 'db', { pick: 'Yes' })
  prepare(s.key, 'decision:db', { text: 'Measure first.' })
  prepare(s.key, 'todo:db', { text: 'unfinished' })
  expect(compose(current(s).ready, [])).toBe(`Answer to "Which 'db'?" (db): Yes.\n\nChallenged your decision "Use SQL." (db): Measure first.`)
  await sendAnswers(s, undefined, { ask: todo, answer: { pick: 'Done', text: 'Ready.' } })
  expect(local('sid')[0].text).toBe('Done: "Sign in." (db): Ready.')
  expect(questions(s, {}, useStore.getState().local).map((a) => a.status)).toEqual(['open', 'answered', 'open'])
  expect(current(s).ready).toHaveLength(2)
  expect(compose([{ ask: todo, answer: { pick: 'Not needed', text: 'Draft' } }], [])).toBe('Not needed: "Sign in." (db): Draft')
  expect(compose([{ ask: todo, answer: { pick: "Won't do", text: 'Later' } }], [])).toBe(`Won't do: "Sign in." (db): Later`)
})

test('reports do not count as questions, replies go along, replacement ignores an old mark and reply', () => {
  const report = ask('build', { question: 'Ready.\n- Tested', kind: 'report', state: 'finished' })
  const s = session(report)
  expect(openCount(s, {}, {})).toBe(0)
  prepare(s.key, 'report:build', { text: 'Publish.', report_ts: 1 })
  expect(compose(current(s).ready, [])).toBe('About your report "Ready." (build): Publish.')
  useAsks.setState({ marks: { 'branch report:build': { status: 'done', at: 5, ts: 1 } } })
  expect(current(s).ready).toHaveLength(1)
  const next = session({ ...report, ts: 2, at: 2 })
  expect(shown(next).build).toBe('open')
  expect(current(next).ready).toHaveLength(0)
})

test('a prepared answer marks its card, a comment on a to-do does not', () => {
  expect(prepared(ask('a'), { a: { pick: 'Yes' } })).toBe(true)
  expect(prepared(ask('a'), { a: { text: '  ' } })).toBe(false)
  expect(prepared(ask('a', { status: 'answered' }), { a: { pick: 'Yes' } })).toBe(false)
  expect(prepared(ask('b', { kind: 'todo' }), { 'todo:b': { text: 'later' } })).toBe(false)
  expect(prepared(ask('c', { kind: 'decision' }), { 'decision:c': { text: 'no' } })).toBe(true)
})
test('the card list is open by default; folding holds until another card comes, on a phone it stays folded', () => {
  expect(isFolded(undefined, ['decision:a@1'], false)).toBe(false)
  expect(isFolded(['ask:a@1'], ['ask:a@1'], false)).toBe(true)
  expect(isFolded(['ask:a@1', 'todo:b@1'], ['todo:b@1'], false)).toBe(true) // one was settled
  expect(isFolded(['ask:a@1'], ['ask:a@1', 'report:c@2'], false)).toBe(false)
  expect(isFolded(['ask:a@1'], ['ask:a@3'], false)).toBe(false) // asked again
  expect(isFolded(undefined, ['ask:a@1'], true)).toBe(true)
  expect(isFolded(['ask:a@1'], ['ask:a@1', 'todo:b@2'], true)).toBe(true)
})
