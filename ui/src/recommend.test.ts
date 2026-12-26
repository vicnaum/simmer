import { expect, test } from 'vitest'
import { recommend, payback, namesGoalOrBreak, distillGoal, DISTILL_INSTRUCTION, type Facts } from './recommend'

// Opus at Simmer's prices: a cold wake writes $8/M, a warm turn reads $0.2/M.
const base = (over: Partial<Facts> = {}): Facts => ({
  place: 'slim',
  ctx: 900_000,
  window: 1_000_000,
  slims: 0,
  modes: { asis: { ctx: 900_000 }, strip: { ctx: 450_000 }, offload: { ctx: 300_000 } },
  warm: false,
  write: 8e-6,
  read: 0.2e-6,
  message: '',
  distill: true,
  ...over,
})

test('payback matches the arithmetic in the doc', () => {
  // from 900k: a first strip to 450k pays back after about 38 requests, a repeat strip to 720k after about 155
  expect(payback(900_000, 450_000, 8e-6, 0.2e-6)).toBe(38)
  expect(payback(900_000, 720_000, 8e-6, 0.2e-6)).toBe(155)
  expect(payback(900_000, 900_000, 8e-6, 0.2e-6)).toBe(Infinity)
})

test('R1: a repeat strip that frees under 25% leads with Smart distill, else Strip + offload', () => {
  const weak = { asis: { ctx: 900_000 }, strip: { ctx: 760_000 }, offload: { ctx: 300_000 } }
  expect(recommend(base({ slims: 1, modes: weak })).mode).toBe('sdistill')
  expect(recommend(base({ slims: 1, modes: weak })).reason).toContain('16%')
  expect(recommend(base({ slims: 1, modes: weak, distill: false })).mode).toBe('offload')
  expect(recommend(base({ slims: 0, modes: weak })).mode).toBe('strip') // a first strip: Strip
  expect(recommend(base({ slims: 3 })).mode).toBe('strip') // a repeat strip that still frees 50%
})

test('R3: cold wakes stay As is unless the slim saves at least $1', () => {
  const small = base({ place: 'cold', ctx: 200_000, modes: { asis: { ctx: 200_000 }, strip: { ctx: 120_000 } } })
  expect(recommend(small).mode).toBe('asis')
  expect(recommend(base({ place: 'cold' })).mode).toBe('strip')
  expect(recommend(base({ place: 'cold' })).reason).toContain('$3.60')
})

test('R4: a warm session far from the wall waits for the cold cache when payback is over 50 turns', () => {
  const repeat = { asis: { ctx: 800_000 }, strip: { ctx: 640_000 } }
  expect(recommend(base({ warm: true, ctx: 800_000, modes: repeat })).mode).toBe('asis')
  expect(recommend(base({ warm: true, ctx: 800_000, modes: repeat })).reason).toMatch(/about \d+ turns/)
  const first = { asis: { ctx: 800_000 }, strip: { ctx: 300_000 } }
  expect(recommend(base({ warm: true, ctx: 800_000, modes: first })).mode).toBe('strip')
  // near the wall (85%+), or cold: no waiting
  expect(recommend(base({ warm: true, modes: { asis: { ctx: 900_000 }, strip: { ctx: 800_000 } } })).mode).toBe('strip')
  expect(recommend(base({ ctx: 800_000, modes: repeat })).mode).toBe('strip')
})

test('R5: a big session slimmed twice, with a new goal or a break in the message, gets Smart distill', () => {
  const said = (message: string, over: Partial<Facts> = {}) => recommend(base({ slims: 2, message, ...over })).mode
  expect(said("You're at 855k context - so please be wise and save it so you don't run out during the night tonight")).toBe('sdistill')
  expect(said('Next I will want to start working on the common launcher')).toBe('sdistill')
  expect(said('so we can safely continue towards our goal on Sunday')).toBe('sdistill')
  expect(said('fix the button')).toBe('strip')
  expect(said('see you tomorrow', { slims: 1 })).toBe('strip')
  expect(said('see you tomorrow', { ctx: 600_000, modes: { asis: { ctx: 600_000 }, strip: { ctx: 300_000 } } })).toBe('strip')
})

test('the R2 card never recommends As is', () => {
  const repeat = { asis: { ctx: 800_000 }, strip: { ctx: 640_000 } }
  expect(recommend(base({ place: 'card', warm: true, ctx: 800_000, modes: repeat })).mode).toBe('strip')
})

test('goal and break words', () => {
  expect(namesGoalOrBreak("I'm off for today")).toBe('a break')
  expect(namesGoalOrBreak('New goal: ship it')).toBe('a new goal')
  expect(namesGoalOrBreak('Продолжим завтра')).toBe('a break')
  expect(namesGoalOrBreak('nothing here')).toBe('')
})

test('the goal box starts with the default instruction and ends in "Next goal: "', () => {
  expect(distillGoal()).toBe(DISTILL_INSTRUCTION)
  expect(DISTILL_INSTRUCTION.endsWith('Next goal: ')).toBe(true)
  expect(distillGoal('  ship the launcher ')).toBe(DISTILL_INSTRUCTION + 'ship the launcher')
  expect(distillGoal('x'.repeat(5000)).length).toBe(4000)
  expect(DISTILL_INSTRUCTION).not.toMatch(/[\u2013\u2014]/)
})

test('mail over a third changes weak strip, cold savings and manual overrides', () => {
  const modes = { strip: { ctx: 850000 }, stripmail: { ctx: 400000, mail: .4, count: 5 } }
  const f = base({ modes, slims: 1 })
  expect(recommend(f).mode).toBe('strip')
  expect(recommend(f, false).mode).toBe('sdistill')
  expect(recommend({ ...f, place: 'cold' }).mode).toBe('strip')
  modes.stripmail.mail = 1 / 3
  expect(recommend(f).mode).toBe('sdistill')
  expect(recommend(f, true).mode).toBe('strip')
})

test('a weak repeat strip leads to Trim dialogue when it can run, else to Smart distill', () => {
  const facts = {
    place: 'card' as const, ctx: 900_000, window: 1_000_000, slims: 2, warm: false, write: 0, read: 0, distill: true,
    modes: { strip: { ctx: 800_000 }, trim: { ctx: 300_000 } } as Record<string, { ctx?: number; error?: string }>,
  }
  expect(recommend(facts).mode).toBe('trim')
  facts.modes.trim = { error: 'nothing to trim' }
  expect(recommend(facts).mode).toBe('sdistill')
})

test('the readers of Trim count against what it saves on a cold wake', () => {
  const facts = {
    place: 'cold' as const, ctx: 500_000, window: 1_000_000, slims: 1, warm: false, write: 8 / 1e6, read: 0, distill: true,
    modes: { strip: { ctx: 450_000 }, trim: { ctx: 200_000, extra: 1 } },
  }
  expect(recommend(facts)).toMatchObject({ mode: 'trim', reason: expect.stringContaining('$1.40') })
  expect(recommend({ ...facts, modes: { ...facts.modes, trim: { ctx: 200_000, extra: 2 } } }).mode).toBe('asis')
})
