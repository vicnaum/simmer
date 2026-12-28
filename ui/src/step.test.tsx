import { test, expect, vi, afterEach } from 'vitest'
import { failure, perform, post, type ResponseInfo } from './actions'
import { stepName } from './Step'
import { useStore } from './store'

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  useStore.setState(useStore.getInitialState(), true)
})
/** A server that loses the first answer and then tells these outcomes, one per question. */
function server(...outcomes: object[]) {
  vi.useFakeTimers()
  const calls: { path: string; body: Record<string, unknown> }[] = []
  let id = ''
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) : {}
    calls.push({ path, body })
    if (path.startsWith('/api/step?')) return Response.json({ step: { id, action: 'resume', slim: true, since: 1, phase: 'Making the smaller copy' } })
    if (path !== '/api/step') {
      id = body.step
      throw new TypeError('Load failed')
    }
    expect(body.id).toBe(id)
    const next = outcomes.shift()!
    if (next instanceof Error) throw next
    return Response.json({ id, action: 'resume', slim: true, since: 1, ...next })
  }))
  return calls
}
const settle = async <T,>(work: Promise<T>) => {
  const done = work.then((value) => ({ value }), (error) => ({ error }))
  await vi.advanceTimersByTimeAsync(30000)
  return done as Promise<{ value?: T; error?: unknown }>
}

test('a lost answer is asked for until the step ends, and counts like the answer itself', async () => {
  const calls = server({ state: 'running', phase: 'Making the smaller copy' }, new TypeError('offline'), { state: 'running', phase: 'Starting it' },
    { state: 'done', status: 200, result: { ok: true, fork: 'new' } })
  const work = post<ResponseInfo>('resume', { sid: 'old', slim: 'strip' })
  await vi.advanceTimersByTimeAsync(100)
  expect(useStore.getState().steps.old).toMatchObject({ phase: 'Making the smaller copy' })
  await vi.advanceTimersByTimeAsync(2000)
  expect(useStore.getState().steps.old).toMatchObject({ lost: true })
  expect((await settle(work)).value).toMatchObject({ fork: 'new' })
  expect(useStore.getState().steps.old).toBeUndefined()
  expect(calls.filter((c) => c.path === '/api/resume')).toHaveLength(1) // never started twice
})
test('how it failed, or that nothing happened, is said plainly', async () => {
  const say = async (outcome: object) => {
    server(outcome)
    const { error } = await settle(post('slim', { sid: 'old' }))
    vi.useRealTimers()
    return failure(error)
  }
  expect(await say({ state: 'done', status: 400, result: { error: 'its folder is gone' } })).toBe('its folder is gone')
  expect(await say({ state: 'void' })).toContain('nothing happened. You can try again')
  expect(await say({ state: 'interrupted' })).toContain('restarted in the middle')
})
test('the button stays busy until the end is known', async () => {
  server({ state: 'running' }, { state: 'running' }, { state: 'done', status: 200, result: {} })
  const work = perform('old', 'resume:old', async () => void (await post('resume', { sid: 'old' })))
  await vi.advanceTimersByTimeAsync(3000)
  expect(useStore.getState().busy['resume:old']).toBe(true)
  await settle(work)
  expect(useStore.getState().busy['resume:old']).toBe(false)
  expect(useStore.getState().notices.old).toBe('')
})
test('names what it does', () => {
  expect(stepName({ id: '', since: 0, action: 'resume', slim: true })).toBe('Slimming this session')
  expect(stepName({ id: '', since: 0, action: 'resume' })).toBe('Waking this session')
})
