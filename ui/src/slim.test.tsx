import { StripOptions, stripMode, useStripOptions, withStrip } from './StripOptions'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test, vi } from 'vitest'
import { Slim, keepNumber, nudgeDue } from './Slim'
import { getSlimEstimate } from './stream'
import type { Session } from './types'

test('Slim shows five pending rows and lets As is resume immediately', () => {
  const s = { sid: 'example', ctx: 10000, cost: { turn_cold: 1 } } as Session
  const html = renderToStaticMarkup(<Slim s={s} blocked={false} close={() => {}} />)
  expect(html.match(/Estimating…/g)).toHaveLength(5)
  expect(html.match(/<button[^>]*>Resume<\/button>/)?.[0]).toMatch(/^<button(?![^>]*disabled)/)
})

test('slow estimates get five minutes and a readable timeout', async () => {
  const timeout = vi.spyOn(AbortSignal, 'timeout')
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Fetch is aborted')))
  try {
    await expect(getSlimEstimate('example', 10)).rejects.toThrow('Estimation timed out')
    expect(timeout).toHaveBeenCalledWith(300000)
  } finally {
    timeout.mockRestore()
    vi.unstubAllGlobals()
  }
})

test('Slim lists As is, Strip and Smart distill, with the rest under More options', () => {
  const s = { sid: 'example', ctx: 10000, cost: { turn_cold: 1 } } as Session
  const html = renderToStaticMarkup(<Slim s={s} blocked={false} close={() => {}} />)
  const order = ['value="asis"', 'value="strip"', 'value="sdistill"', 'More options…', 'value="offload"', 'value="distill"', 'value="smart"']
  const at = order.map((v) => html.indexOf(v))
  expect(at.every((n) => n >= 0)).toBe(true)
  expect([...at].sort((a, b) => a - b)).toEqual(at)
  expect(html).not.toContain('<details class="slimmore" open')
  expect(html).not.toMatch(/>Smart distill…<\/button>/) // no separate button: Smart distill is a row
})

test('Continue shows Smart distill but it cannot run there', () => {
  const s = { sid: 'example', key: 'example', ctx: 10000, cost: { turn_cold: 1 } } as Session
  const html = renderToStaticMarkup(<Slim s={s} blocked={false} close={() => {}} destination="b" />)
  expect(html).toMatch(/value="sdistill" disabled=""|disabled="" [^>]*value="sdistill"/)
  expect(html).toContain('distill first, then continue')
})

test('the 85% card shows once per growth step and only at an idle moment', () => {
  const s = { cli: 'claude', running: true, kind: 'bg', status: 'idle', ctx: 860000, window: 1000000 } as Session
  expect(nudgeDue(s, null, false)).toBe(true)
  expect(nudgeDue({ ...s, ctx: 840000 }, null, false)).toBe(false)
  expect(nudgeDue({ ...s, status: 'busy' }, null, false)).toBe(false)
  expect(nudgeDue({ ...s, pending: ['task'] }, null, false)).toBe(false)
  expect(nudgeDue({ ...s, agent_slim: { by: 'x', mode: 'strip', state: 'waiting' } }, null, false)).toBe(false)
  expect(nudgeDue(s, null, true)).toBe(false)
  expect(nudgeDue(s, 860000, false)).toBe(false)
  expect(nudgeDue({ ...s, ctx: 905000 }, 860000, false)).toBe(false)
  expect(nudgeDue({ ...s, ctx: 910000 }, 860000, false)).toBe(true)
  expect(nudgeDue({ ...s, ctx: 855000 }, 960000, false)).toBe(true) // slimmed since the dismissal
})

test('Continue with a turn running lists it and offers Stop it and continue', () => {
  const s = { sid: 'example', key: 'example', ctx: 10000, cost: { turn_cold: 1 }, running: true, kind: 'bg', status: 'busy' } as Session
  const html = renderToStaticMarkup(<Slim s={s} blocked={false} close={() => {}} destination="b" />)
  expect(html).toContain('Running now: the current turn.')
  expect(html).toContain('Stop it and continue on B')
  expect(html).not.toContain('Wait until the session is idle')
})

test('Strip removes everything but the words unless a tick is taken off', () => {
  const groups = { mail: { count: 5, tokens: 3000 }, calls: { count: 9, tokens: 2000 }, hooks: { count: 0, tokens: 0 }, notices: { count: 2, tokens: 10 } }
  function Example({ agent, old }: { agent?: boolean; old?: boolean }) {
    const o = useStripOptions('fixture', { modes: { strip: { ctx: 10000, cost: 1 } }, groups: old ? undefined : groups }, agent)
    return <><StripOptions {...o} />{o.mode('strip')}|{o.mode('trim')}|{o.modes?.[o.name]?.ctx}</>
  }
  const html = renderToStaticMarkup(<Example />)
  expect(html).toContain('strip+mail+calls+hooks+notices+files|trim|4990')
  expect(html).toContain('Agent chat')
  expect(html).not.toContain('Hook output')
  expect(renderToStaticMarkup(<Example agent />)).toContain('strip+calls+hooks+notices+files|trim|7990')
  expect(renderToStaticMarkup(<Example old />)).toBe('strip|trim|10000')
  expect(stripMode(['mail', 'calls', 'hooks', 'notices', 'files'], groups)).toBe('strip')
  expect(withStrip({ strip: { ctx: 10000, cost: 1 } }, groups, 'strip+calls')!['strip+calls']).toMatchObject({ ctx: 8000, cost: 0.8 })
})

test('the box for untouched messages: empty means the usual 10, 0 slims everything', () => {
  expect([keepNumber(''), keepNumber('0'), keepNumber('4'), keepNumber('999'), keepNumber('x')]).toEqual([10, 0, 4, 200, 10])
})
