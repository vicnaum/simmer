import { canOpenTerminal, command } from './controls'
import { expect, test } from 'vitest'
import { advise, availableMode, estimatePlaceholder, mergePreview } from './Slim'
import { continueRestriction, continueWork } from './Menus'
import type { Session } from './types'

test('Continue keeps As is unless a slim saves a dollar on the cold start (R3)', () => {
  const s = { ctx: 300000, window: 1000000, running: false, warm_until: 0, cost: { turn_cold: 2.4, cache_read_per_million: 0.4, turn_warm: 0 } } as Session
  const modes = (strip: number) => ({ asis: { ctx: 300000, cost: 2.4 }, strip: { ctx: strip, cost: strip * 8e-6 }, offload: { ctx: 100000, cost: 0.8 } })
  expect(advise(s, 'continue', { modes: modes(250000) }, '', false)?.mode).toBe('asis')
  expect(advise(s, 'continue', { modes: modes(150000) }, '', false)?.mode).toBe('strip')
  expect(advise(s, 'continue', { pending: true, modes: modes(150000) }, '', false)).toBeUndefined()
  // a repeat strip that frees little: Smart distill can't run on Continue, so it stays As is: offload is only the user's choice
  expect(advise(s, 'continue', { slims: 1, modes: modes(280000) }, '', false)?.mode).toBe('asis')
})

test('Continue is never blocked by running work, only by a terminal or another holder (item 7)', () => {
  const s = { running: true, kind: 'bg', status: 'idle' } as Session
  expect(continueRestriction(s, false, false)).toBe('')
  expect(continueRestriction({ ...s, running: false, status: 'closed' }, false, false)).toBe('')
  expect(continueRestriction({ ...s, kind: 'interactive' }, false, false)).toContain('terminal')
  expect(continueRestriction({ ...s, holders: 2 }, false, false)).toContain('holder')
  expect(continueRestriction({ ...s, status: 'busy' }, false, false)).toBe('')
  expect(continueRestriction(s, true, false)).toBe('')
  expect(continueRestriction({ ...s, pending: ['task'] }, false, false)).toBe('')
  expect(continueRestriction(s, false, true)).toContain('pending')
})

test('the Continue dialog lists the work it would stop', () => {
  const s = { running: true, kind: 'bg', status: 'busy', pending: ['build'],
    outbox: [{ state: 'queued' }, { state: 'delivered' }, { state: 'failed' }] } as unknown as Session
  expect(continueWork(s, true)).toEqual(['the current turn', 'background work (build)', 'a waiting dialog', '2 unsent messages'])
  expect(continueWork({ running: true, kind: 'bg', status: 'shell' } as Session, false)).toEqual(['background commands'])
  expect(continueWork({ running: true, kind: 'bg', status: 'idle' } as Session, false)).toEqual([])
})

test('B jobs can open through Simmer without offering a native command', () => {
  const b = { account: 'b', cli: 'claude', job: 'worker' } as Session
  expect(canOpenTerminal(b)).toBe(true)
  expect(command(b)).toBe('')
  expect(command({ ...b, account: 'a' })).toBe('claude attach worker')
})

test('Continue picks a valid fork when reuse is blocked and preserves a valid user choice', () => {
  const option = { ctx: 100, cost: 1 }
  const preview = { modes: { asis: { ...option, error: 'wrong folder' }, strip: option, offload: option } }
  expect(availableMode('asis', preview)).toBe('strip')
  expect(availableMode('offload', preview)).toBe('offload')
})

test('As is stays usable while fork rows load and keeps account restrictions afterwards', () => {
  const quick = { ticket: 'valid', pending: true, modes: { asis: { ctx: 100, cost: 1 } } }
  expect(estimatePlaceholder()).toBe('Estimating…')
  expect(estimatePlaceholder(quick)).toBe('Estimating…')
  expect(availableMode('asis', quick)).toBe('asis')
  const full = { modes: { asis: quick.modes.asis, strip: { ctx: 80, cost: 0.8 } } }
  const done = mergePreview({ ...quick, modes: { asis: { ...quick.modes.asis, error: 'wrong folder' } } }, full)
  expect(done.ticket).toBe('valid')
  expect(availableMode('asis', done)).toBe('strip')
  expect(estimatePlaceholder(done)).toBe('-')
})
