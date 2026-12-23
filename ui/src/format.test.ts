import { expect, test } from 'vitest'
import { apiCostLabel, sessionTotal, apiNote, setPlanValues, subPrices, usd, weeklyPace } from './format'

test('weekly pace rounds before color thresholds and clamps like the server', () => {
  expect(weeklyPace(50, 303000, 0)).toBe(1)
  expect(weeklyPace(50, 378120, 0)).toBe(1.25)
  expect(weeklyPace(50, 340200, 0)).toBe(1.12)
  expect(weeklyPace(100, 604800, 0)).toBe(9.99)
  expect(weeklyPace(50, 0, 0)).toBeNull()
})

test('prices are API prices until the plan value is measured', () => {
  setPlanValues(null)
  expect(usd(6.9)).toBe('$6.90')
  expect(apiNote(6.9)).toBe('At API prices')
})

test('prices are shown at subscription value', () => {
  setPlanValues({ a: { ratio: 2813.66 / 46, week: 46 }, b: { ratio: 40.1, week: 23 } })
  expect(usd(2813.66)).toBe('$46.00')
  expect(usd(6.9)).toBe('$0.11')
  expect(usd(0.19)).toBe('0.3¢')
  expect(usd(0.0001)).toBe('<0.1¢')
  expect(usd(0)).toBe('0.0¢')
  const tokens = { total: 12000 }
  expect(apiCostLabel({ usd: 9900, tokens } as never, true)).toBe('$162')
  expect(apiCostLabel({ usd: null, tokens } as never, true)).toBe('12K tok')
  expect(subPrices('waking it re-reads 780k tokens (≈$6.24)')).toBe('waking it re-reads 780k tokens (≈$0.10)')
})

test('session and project prices follow billed accounts, including switches', () => {
  const a = { usd: 2813.66, usd_by_provider: { claude: 2813.66 } }
  const b = { usd: 401, usd_by_provider: { 'claude-b': 401 } }
  const split = { ...a.usd_by_provider, ...b.usd_by_provider }
  expect(apiCostLabel(a)).toBe('$46.00')
  expect(apiCostLabel(b)).toBe('$10.00')
  expect(apiCostLabel({ usd: a.usd + b.usd, usd_by_provider: split })).toBe('$56.00')
  expect(apiCostLabel({ usd: 2813.66, usd_by_provider: { codex: 2813.66 } })).toBe('$46.00')
  expect(subPrices('≈$40.10', 'b')).toBe('≈$1.00')
  expect(apiNote(a.usd, a.usd_by_provider)).toContain('61×')
  expect(apiNote(b.usd, b.usd_by_provider)).toContain('40×')
  const rows = [a, b].map(cost => ({ api_cost: { ...cost, current: cost, version: 'v' } }))
  expect(sessionTotal(rows)).toBe('Recorded branch costs · $56.00\nAt API prices: $3,214.66 (mixed)')
})
