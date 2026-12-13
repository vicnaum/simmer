import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { connect } from './stream'
import { useStore } from './store'

class Source extends EventTarget {
  static opened: Source[] = []
  closed = false
  onerror?: () => void
  constructor(public url: string) {
    super()
    Source.opened.push(this)
  }
  close() {
    this.closed = true
  }
  send(name: string, value: unknown) {
    this.dispatchEvent(new MessageEvent(name, { data: JSON.stringify(value) }))
  }
}
let stop: () => void
let page: EventTarget & { hidden: boolean }
beforeEach(() => {
  vi.useFakeTimers()
  page = Object.assign(new EventTarget(), { hidden: false })
  vi.stubGlobal('window', globalThis)
  vi.stubGlobal('document', page)
  vi.stubGlobal('EventSource', Source)
  Source.opened = []
  useStore.setState(useStore.getInitialState(), true)
  stop = connect(3650, 'sid')
})
afterEach(() => {
  stop()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})
const snapshot = { now: 1, sessions: {}, projects: {}, dialogs: [], order: [] }
test('reconnect retains data and opaque cursor, stale stream cannot update it', () => {
  const first = Source.opened[0]
  expect(first.url).not.toContain('conv=')
  first.send('snapshot', snapshot)
  first.send('conv', { sid: 'sid', rows: [], start: 0, end: 0 })
  const data = useStore.getState().data
  expect(data).toEqual(snapshot)
  first.onerror!()
  expect(first.closed).toBe(true)
  vi.advanceTimersByTime(20000)
  expect(Source.opened[1].url).toContain('conv=0')
  first.send('patch', { days: 10 })
  expect(useStore.getState().data).toBe(data)
  expect(useStore.getState().error).toMatch(/onnect/)
  Source.opened[1].send('snapshot', snapshot)
  expect(useStore.getState().error).toBe('')
})
test('visibility closes the live source after one minute and opens once on return', () => {
  const first = Source.opened[0]
  const visibility = (hidden: boolean) => {
    page.hidden = hidden
    page.dispatchEvent(new Event('visibilitychange'))
  }
  visibility(true)
  vi.advanceTimersByTime(30000)
  first.send('ping', {})
  vi.advanceTimersByTime(29999)
  expect(first.closed).toBe(false)
  vi.advanceTimersByTime(1)
  expect(first.closed).toBe(true)
  vi.advanceTimersByTime(50000)
  expect(Source.opened).toHaveLength(1)
  visibility(false)
  visibility(false)
  expect(Source.opened).toHaveLength(2)
  stop()
  visibility(true)
  visibility(false)
  expect(Source.opened).toHaveLength(2)
})
