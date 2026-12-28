import { expect, test } from 'vitest'
import { above } from './Previous'

const pane = { top: 100, bottom: 500 }
test('finds the nearest own message above the screen, and knows when one is on it', () => {
  const at = (...tops: number[]) => tops.map((top) => ({ top, bottom: top + 40 }))
  expect(above(at(-900, -300, 700), pane)).toEqual({ index: 1, visible: false })
  expect(above(at(-900, 200), pane)).toEqual({ index: 0, visible: true })
  expect(above(at(80), pane)).toEqual({ index: -1, visible: true }) // half visible at the upper edge
  expect(above([], pane)).toEqual({ index: -1, visible: false })
  expect(above([{ top: 0, bottom: 0 }], pane)).toEqual({ index: -1, visible: false }) // hidden rows don't count
})
