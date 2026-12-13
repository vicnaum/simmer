import { expect, test } from 'vitest'
import { apiCostLabel, apiNote, setPlanValue, subPrices, usd, weeklyPace } from './format'

test('weekly pace rounds before color thresholds and clamps like the server', () => {
  expect(weeklyPace(50, 303000, 0)).toBe(1)
  expect(weeklyPace(50, 378120, 0)).toBe(1.25)
  expect(weeklyPace(50, 340200, 0)).toBe(1.12)
  expect(weeklyPace(100, 604800, 0)).toBe(9.99)
  expect(weeklyPace(50, 0, 0)).toBeNull()
})

test('prices are API prices until the plan value is measured', () => {
  setPlanValue(null)
  expect(usd(6.9)).toBe('$6.90')
  expect(apiNote(6.9)).toBe('At API prices')
})

test('prices are shown at subscription value', () => {
  setPlanValue({ ratio: 69.0, week: 46 })
  expect(usd(3174)).toBe('$46.00')
  expect(usd(6.9)).toBe('$0.10')
  expect(usd(0.19)).toBe('0.3¢')
  expect(usd(0.0001)).toBe('<0.1¢')
  expect(usd(0)).toBe('0.0¢')
  const tokens = { total: 12000 }
  expect(apiCostLabel({ usd: 9900, tokens } as never, true)).toBe('$143')
  expect(apiCostLabel({ usd: null, tokens } as never, true)).toBe('12K tok')
  expect(subPrices('waking it re-reads 780k tokens (≈$6.24)')).toBe('waking it re-reads 780k tokens (≈9.0¢)')
})
