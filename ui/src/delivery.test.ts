import { test, expect, vi, afterEach } from 'vitest'
import { change, enqueue, local, reconcile, recover, remote } from './delivery'
import { interrupt } from './Edit'
import { useStore } from './store'
import type { Session, Row } from './types'
const s = { sid: 'sid', key: 'branch', running: true, kind: 'bg', cli: 'claude' } as Session
afterEach(() => {
  vi.unstubAllGlobals()
  useStore.setState(useStore.getInitialState(), true)
})
test('lost response checks the same message without a second send', async () => {
  const fetch = vi.fn(async (path: string, init: RequestInit) => {
    const b = JSON.parse(String(init.body))
    if (path === '/api/send') throw Error('connection lost')
    return Response.json({ item: { id: b.client_id, text: b.text, state: 'queued' } })
  })
  vi.stubGlobal('fetch', fetch)
  enqueue(s, 'hello')
  await vi.waitFor(() => expect(local(s.sid)[0]?.state).toBe('queued'))
  expect(fetch.mock.calls.map(([url]) => url)).toEqual(['/api/send', '/api/send-status'])
  expect(new Set(fetch.mock.calls.map(([, init]) => JSON.parse(String(init.body)).client_id)).size).toBe(1)
})
test('receipt consumes exactly one matching prompt after the cursor with the same files', () => {
  const i = remote(s.sid, { id: 'a', text: 'Hi', state: 'handed', files: ['/a b'], receipt: { after: 2 } })
  const row = { k: 'prompt', text: 'Hi\n\n"/a b"', pos: 2 } as Row
  const r = reconcile(s.sid, [{ ...row, pos: 1 }, row], [i, { ...i, id: 'b' }], [i])
  expect(r.matched.get(2)).toBe(i)
  expect(r.pending.map((p) => p.id)).toEqual(['b'])
})
test('a cold confirmation holds following sends', async () => {
  const fetch = vi.fn(async () =>
    Response.json({ error: 'confirm', needs_confirm: true, cost: 1 }, { status: 409 }),
  )
  vi.stubGlobal('fetch', fetch)
  enqueue(s, 'one')
  enqueue(s, 'two')
  await vi.waitFor(() => expect(local(s.sid).map((i) => i.state)).toEqual(['confirm', 'waiting']))
  expect(fetch).toHaveBeenCalledTimes(1)
})
import { beforeEach } from 'vitest'
beforeEach(() => {
  vi.stubGlobal('window', globalThis)
  const items = new Map<string, string>()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => items.get(key) ?? null,
    setItem: (key: string, v: string) => items.set(key, v),
    removeItem: (key: string) => items.delete(key),
  })
})
test('server owned unconfirmed message releases the session lock', async () => {
  const fetch = vi.fn(async (path: string, init: RequestInit) => {
    const b = JSON.parse(String(init.body))
    if (path === '/api/send' && b.text === 'one') throw Error('connection lost')
    return Response.json({
      item: { id: b.client_id, text: b.text, state: b.text === 'one' ? 'unconfirmed' : 'queued' },
    })
  })
  vi.stubGlobal('fetch', fetch)
  enqueue(s, 'one')
  enqueue(s, 'two')
  await vi.waitFor(() => expect(local(s.sid).map((i) => i.state)).toEqual(['unconfirmed', 'queued']))
  expect(fetch.mock.calls.map(([url]) => url)).toEqual(['/api/send', '/api/send-status', '/api/send'])
})

test('delivered records disappear even when their prompt is outside the visible window', () => {
  const item = remote(s.sid, { id: 'a', text: 'older', state: 'delivered' })
  const newer = { k: 'prompt', pos: 401, text: 'newer' } as Row
  expect(reconcile(s.sid, [newer], [], [item]).pending).toEqual([])
  expect(reconcile(s.sid, [], [item], []).pending).toEqual([])
  expect(reconcile(s.sid, [{ ...newer, text: item.text }], [], [item]).matched.size).toBe(1)
})

test('upload completed behind a cold confirmation survives reload', async () => {
  vi.stubGlobal('fetch', async () =>
    Response.json({ error: 'confirm', needs_confirm: true, cost: 1 }, { status: 409 }),
  )
  enqueue(s, 'one')
  await vi.waitFor(() => expect(local(s.sid)[0]?.state).toBe('confirm'))
  const file = { kind: 'file' as const, name: 'notes', path: '', upload: Promise.resolve() }
  enqueue(s, 'two', [file])
  file.path = '/uploads/notes'
  await file.upload
  const saved = JSON.parse(localStorage.getItem('sess.pending.' + local(s.sid)[1].id)!)
  expect(saved.item.attachments[0].path).toBe(file.path)
})

test('Esc while a message is still being sent stops the turn it starts', async () => {
  const calls: string[] = []
  let land = () => {}
  vi.stubGlobal('fetch', async (path: string, init: RequestInit) => {
    calls.push(path)
    const b = JSON.parse(String(init.body))
    if (path === '/api/send') {
      await new Promise<void>((resolve) => (land = resolve))
      return Response.json({ item: { id: b.client_id, text: b.text, state: 'delivered' } })
    }
    // The first Esc arrives before Claude reports the turn as running.
    return Response.json(
      calls.filter((c) => c === '/api/key').length === 1
        ? { stopped: true, sent: null }
        : { stopped: true, sent: 'esc' },
    )
  })
  enqueue(s, 'oops')
  await vi.waitFor(() => expect(calls).toEqual(['/api/send']))
  const stopping = interrupt(s)
  await new Promise((resolve) => setTimeout(resolve, 150))
  expect(calls).toEqual(['/api/send'])
  land()
  await stopping
  expect(calls).toEqual(['/api/send', '/api/key', '/api/key'])
})

test('an entry left by the old page is dropped, real ones are restored', () => {
  const item = { id: 'ok', text: 'hello', attachments: [], state: 'failed', created: 1 }
  const store: Record<string, string> = {
    'sess.pending.sid': JSON.stringify([item]),
    'sess.pending.ok': JSON.stringify({ sid: 'sid', item }),
  }
  const methods = {
    getItem: (k: string) => store[k] ?? null,
    setItem: (k: string, v: string) => void (store[k] = v),
    removeItem: (k: string) => void delete store[k],
  }
  for (const name of Object.keys(methods)) Object.defineProperty(store, name, { value: methods[name as 'getItem'] })
  vi.stubGlobal('localStorage', store)
  vi.stubGlobal('sessionStorage', { getItem: () => null })
  vi.stubGlobal('window', { addEventListener: () => {} })
  vi.stubGlobal('fetch', async () => Response.json({}))
  recover()
  expect(local('sid').map((i) => i.id)).toEqual(['ok'])
  expect(Object.keys(store)).toEqual(['sess.pending.ok'])
})

const list = (sid: string) => ({ sessions: { branch: { ...s, sid } }, projects: {}, dialogs: [] }) as never
test('a message that asked for a cold wake moves to the slimmed copy and goes out there', async () => {
  const fetch = vi.fn(async (path: string, init: RequestInit) => {
    const b = JSON.parse(String(init.body))
    return b.sid === 'sid'
      ? Response.json({ error: 'cold', needs_confirm: true, cost: 6 }, { status: 409 })
      : Response.json({ item: { id: b.client_id, text: b.text, state: 'queued' } })
  })
  vi.stubGlobal('fetch', fetch)
  useStore.setState({ data: list('sid') })
  enqueue(s, 'hello')
  await vi.waitFor(() => expect(local('sid')[0]?.state).toBe('confirm'))
  useStore.setState({ data: list('copy') })
  await vi.waitFor(() => expect(local('copy')[0]?.state).toBe('queued'))
  expect(local('sid')).toEqual([])
  expect(fetch).toHaveBeenCalledTimes(2)
})
test('an old stranded message is shown in the copy but not sent by itself', async () => {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  const asks = { key: 'branch', answers: { a: { text: 'mine' } }, notneeded: [] }
  const item = { id: 'x', text: 'late', state: 'confirm', created: 1, attachments: [], asks }
  useStore.setState({ local: { gone: [item] } } as never)
  useStore.setState({ data: list('copy') })
  await vi.waitFor(() => expect(local('copy')[0]).toMatchObject({ id: 'x', state: 'failed', asks }))
  expect(local('gone')).toEqual([])
  expect(JSON.parse(localStorage.getItem('sess.pending.x')!).sid).toBe('copy')
  expect(fetch).not.toHaveBeenCalled()
})

test('editing a queued message takes it out of the queue first, saving puts it back', async () => {
  const calls: [string, string][] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
    const b = JSON.parse(String(init.body))
    calls.push([path, b.text])
    const state = path.endsWith('hold') ? 'editing' : 'queued'
    return Response.json({ item: { id: b.id, text: path.endsWith('edit') ? b.text : 'old', state } })
  }))
  const item = remote(s.sid, { id: 'a', text: 'old', state: 'queued' })
  await change(s, item, 'hold')
  expect(local(s.sid)[0]).toMatchObject({ state: 'editing', text: 'old' })
  await change(s, local(s.sid)[0], 'edit', 'new')
  expect(local(s.sid)[0]).toMatchObject({ state: 'queued', text: 'new' })
  expect(calls.map(([path]) => path)).toEqual(['/api/outbox/hold', '/api/outbox/edit'])
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ error: 'Too late to edit: this message is already being delivered.' }, { status: 400 })))
  await expect(change(s, item, 'hold')).rejects.toThrow('Too late')
})
