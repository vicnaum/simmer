import { expect, test } from 'vitest'
import { modelLabel } from './Settings'
test('model ids read like their names', () => {
  expect(['claude-opus-4-8', 'claude-opus-5-6', 'claude-haiku-4-5-20251001', 'claude-fable-5', 'other'].map(modelLabel)).toEqual([
    'Opus 4.8', 'Opus 5.6', 'Haiku 4.5', 'Fable 5', 'other'])
})
