import { test, expect, vi, afterEach } from 'vitest'
import { archive, closeSession, resume, starInProject } from './controls'
import { useStore } from './store'
import { validation, answerText } from './Dialogs'
import { quoteText } from './Links'
import { failure } from './actions'
import type { Session, Snapshot } from './types'
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  useStore.setState(useStore.getInitialState(), true)
})
test('resume always targets the requested row and rechecks its sid', async () => {
  const fetch = vi.fn(async (_path: string, _init: RequestInit) => Response.json({}))
  vi.stubGlobal('fetch', fetch)
  const row = { key: 'other', sid: 'other-id', ctx: 1, cli: 'claude', running: false } as Session
  useStore.setState({ selected: 'current', data: { sessions: { other: row } } as unknown as Snapshot })
  await resume({ ...row, sid: 'old-id' })
  expect(fetch).not.toHaveBeenCalled()
  await resume(row)
  expect(JSON.parse(String(fetch.mock.calls[0][1].body))).toEqual({ sid: 'other-id', step: expect.any(String) })
  row.ctx = 60000
  await resume(row)
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(useStore.getState().slim).toBe(row.sid)
})
test('clipboard errors stay local', () => expect(failure(new Error('Copy failed'))).toBe('Copy failed'))
test('quote preserves blank lines and never splits a surrogate pair', () => {
  expect(quoteText('first\n\nnext')).toBe('> first\n>\n> next\n\n')
  expect(quoteText('x'.repeat(19999) + '🍎')).toBe('> ' + 'x'.repeat(19999) + '\n\n')
})
test('multi-select keeps custom text, MCP validates integer and date-time', () => {
  expect(
    answerText({ id: 'i', question: 'Q', header: '', multiSelect: true }, ['red', 'blue'], ' green '),
  ).toBe('red, blue, green')
  expect(validation({ title: '', key: 'n', type: 'integer' }, 1.5)).toContain('whole')
  expect(validation({ title: '', key: 't', type: 'string', format: 'date-time' }, '2026-03-01')).toContain(
    'time zone',
  )
})

function actionSession(key: string, fields: Partial<Session> = {}) {
  return {
    key, sid: key + '-sid', title: key, cli: 'claude', kind: 'bg', running: true,
    status: 'idle', state: 'active', ctx: 75000, ...fields,
  } as Session
}
function actionData(...sessions: Session[]) {
  const snapshot = {
    sessions: Object.fromEntries(sessions.map((s) => [s.key, s])), projects: {}, order: [], dialogs: [],
  } as unknown as Snapshot
  useStore.setState({ data: snapshot, server: snapshot })
}
test('idle close and undo address the same transcript without sending a message', async () => {
  vi.useFakeTimers()
  const s = actionSession('idle')
  actionData(s)
  const fetch = vi.fn(async (_path: string, _init: RequestInit) =>
    Response.json({ ok: true, activity: { status: 'idle' } }),
  )
  vi.stubGlobal('fetch', fetch)
  await closeSession(s)
  expect(useStore.getState().panel).toBeUndefined()
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    '/api/transcript?limit=1&sid=idle-sid', '/api/stop',
  ])
  const [undo] = useStore.getState().undo
  expect(undo.message).toBe('Closed')
  await undo.run()
  expect(fetch.mock.calls[2][0]).toBe('/api/resume')
  expect(JSON.parse(String(fetch.mock.calls[2][1].body))).toEqual({ sid: s.sid, step: expect.any(String) })
  expect(useStore.getState().slim).toBe('')
})
test('an idle row with a running subagent requires confirmation before close', async () => {
  const s = actionSession('with-agent')
  actionData(s)
  vi.stubGlobal('location', { hash: '' })
  const fetch = vi.fn(async () => Response.json({
    activity: { status: 'idle', agents: [{ id: 'child', finished: false }] },
  }))
  vi.stubGlobal('fetch', fetch)
  await closeSession(s)
  expect(fetch).toHaveBeenCalledOnce()
  expect(useStore.getState().panel).toMatchObject({
    kind: 'stop', key: s.key, risk: expect.stringContaining('subagents'),
  })
})
test('archive undo restores the workers it archived and resumes only processes it stopped', async () => {
  vi.useFakeTimers()
  const s = actionSession('group')
  const idle = actionSession('worker-idle', { parent: s.key, role: 'worker' })
  const busy = actionSession('worker-busy', { parent: s.key, role: 'worker', status: 'busy' })
  actionData(s, idle, busy)
  const calls: [string, { sid: string; archive?: boolean; stop?: boolean }][] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    const body = JSON.parse(String(init.body))
    calls.push([url, body])
    if (body.sid === busy.sid && body.stop)
      return Response.json({ error: 'it is busy' }, { status: 400 })
    return Response.json({ ok: true, stopped: body.stop ? 'stopped' : null })
  }))
  await archive(s, true, true, [idle, busy])
  await useStore.getState().undo[0].run()
  expect(calls.filter(([url, body]) => url === '/api/archive' && body.archive === false)
    .map(([, body]) => body.sid)).toEqual([s.sid, idle.sid, busy.sid])
  expect(calls.filter(([url]) => url === '/api/resume').map(([, body]) => body.sid)).toEqual([s.sid, idle.sid])
})

test('dropping an archived session on Recent unarchives it before starring', async () => {
  vi.useFakeTimers()
  const s = actionSession('star-from-archive', { state: 'done', running: false, kept: false })
  actionData(s)
  const fetch = vi.fn(async (_url: string, _init: RequestInit) => Response.json({ ok: true }))
  vi.stubGlobal('fetch', fetch)
  await starInProject(s)
  expect(fetch.mock.calls.map(([url, init]) => [url, JSON.parse(String(init.body))])).toEqual([
    ['/api/archive', { sid: s.sid, key: s.key, archive: false, stop: false, step: expect.any(String) }],
    ['/api/keep', { key: s.key, kept: true }],
  ])
})

test('restart targets the clicked session and its own daemon even for duplicate job ids', async () => {
  const { restartTarget } = await import('./Restart')
  const row = { sid: 'first', job: 'shared' } as Session
  expect(restartTarget(row)).toEqual({ sid: 'first', job: 'shared', account: 'a' })
  expect(restartTarget({ ...row, sid: 'second', account: 'b' })).toEqual({
    sid: 'second', job: 'shared', account: 'b',
  })
})
