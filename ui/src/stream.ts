import { append, conversation, receive, useStore } from './store'
import type { Transcript } from './types'

export async function get<T>(path: string, signal = AbortSignal.timeout(30000)): Promise<T> {
  const response = await fetch(path, { signal })
  const body = await response.json()
  if (!response.ok || body.error) throw new Error(body.error || 'HTTP ' + response.status)
  return body
}

let boot = ''
export function connect(days: number, sid: string) {
  let stream: EventSource | undefined,
    hidden: number,
    note: number,
    retry: number,
    watch: number,
    disposed = false
  const abort = new AbortController()
  function start() {
    note = window.setTimeout(() => useStore.setState({ error: 'Connecting…' }), 1500)
    const query = new URLSearchParams({ days: String(days) })
    const end = useStore.getState().conversations[sid]?.end
    if (sid) query.set('sid', sid)
    if (end != null) query.set('conv', String(end))
    const source = (stream = new EventSource('/api/events?' + query))
    function fail(message = 'Connection lost. Reconnecting…') {
      if (disposed || stream !== source || retry) return
      source.close()
      clearTimeout(note)
      clearTimeout(watch)
      useStore.setState({ error: message })
      retry = window.setTimeout(start, 1500)
    }
    function alive() {
      clearTimeout(watch)
      watch = window.setTimeout(() => fail(), 45000)
    }
    retry = 0
    alive()
    source.onerror = () => fail()
    for (const name of ['hello', 'snapshot', 'patch', 'conv', 'activity', 'distill', 'ping'] as const) {
      source.addEventListener(name, (event) => {
        if (disposed || stream !== source || retry) return
        alive()
        try {
          const value = JSON.parse((event as MessageEvent).data)
          if (name === 'hello') {
            if (value.v !== 1) return fail('Unsupported event stream')
            if (boot && boot !== value.boot) {
              get<{ token: string }>(
                '/api/token',
                AbortSignal.any([abort.signal, AbortSignal.timeout(10000)]),
              )
                .then(({ token }) => {
                  if (!disposed && stream === source && !retry) {
                    boot = value.boot
                    useStore.setState({ token })
                  }
                })
                .catch(() => fail())
            } else boot = value.boot
          } else if (name === 'snapshot' || name === 'patch') {
            clearTimeout(note)
            receive(name, value)
          } else if (name === 'distill' && sid === value.sid)
            useStore.setState((s) => ({ distill: { ...s.distill, [sid]: value } }))
          else if (name === 'conv' && sid === value.sid) conversation(sid, (c) => append(c, value))
          else if (name === 'activity' && sid === value.sid)
            conversation(sid, (c) => c && { ...c, activity: value })
        } catch (e) {
          fail(e instanceof Error ? e.message : String(e))
        }
      })
    }
  }
  function pause() {
    stream?.close()
    stream = undefined
    clearTimeout(note)
    clearTimeout(retry)
    clearTimeout(watch)
  }
  function visibility() {
    clearTimeout(hidden)
    if (document.hidden) hidden = window.setTimeout(pause, 60000)
    else if (!stream) start()
  }
  document.addEventListener('visibilitychange', visibility)
  start()
  visibility()
  return () => {
    disposed = true
    abort.abort()
    clearTimeout(hidden)
    document.removeEventListener('visibilitychange', visibility)
    pause()
  }
}

export async function earlier(key: string, query: string) {
  const old = useStore.getState().conversations[key]
  if (!old?.start || old.earlier) return
  conversation(key, () => ({ ...old, earlier: true, earlierError: undefined }))
  try {
    const part = await get<Transcript>(
      '/api/transcript?' + query + '&limit=250&before=' + encodeURIComponent(old.start),
    )
    conversation(key, (c) =>
      c?.generation === old.generation
        ? { ...c, start: part.start, rows: part.rows.concat(c.rows), earlier: false }
        : undefined,
    )
  } catch (e) {
    conversation(key, (c) =>
      c?.generation === old.generation
        ? { ...c, earlier: false, earlierError: e instanceof Error ? e.message : String(e) }
        : undefined,
    )
  }
}

export async function getSlimEstimate<T>(sid: string, keep: number | 'auto'): Promise<T> {
  const signal = AbortSignal.timeout(300000)
  try {
    return await get<T>('/api/slim-estimate?' + new URLSearchParams({ sid, keep: String(keep) }), signal)
  } catch (e) {
    if (signal.aborted || (e instanceof Error && /abort|timeout/i.test(e.name + ' ' + e.message)))
      throw Error('Estimation timed out. Reopen the dialog to retry.')
    throw e
  }
}
