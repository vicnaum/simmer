import { expect, test } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { fmtTime, fullTime, shortTime } from './format'
import { Messages } from './Messages'
import type { Row } from './types'

test('the date shows only when it is not today, the year only when it is another one', () => {
  const today = new Date(2026, 11, 28, 16, 30)
  expect(shortTime(new Date(2026, 11, 28, 9, 5).getTime(), today)).not.toMatch(/Dec|28/)
  expect(shortTime(new Date(2026, 11, 27, 9, 5).getTime(), today)).toMatch(/27/)
  expect(shortTime(new Date(2026, 11, 27, 9, 5).getTime(), today)).not.toMatch(/2026/)
  expect(shortTime(new Date(2025, 11, 27, 9, 5).getTime(), today)).toMatch(/2025/)
  expect(shortTime('')).toBe('')
  const evening = new Date(2026, 11, 28, 16, 5).getTime()
  for (const text of [shortTime(evening, today), fmtTime(evening), fullTime(evening)]) expect(text).toMatch(/16:05/)
  expect(shortTime(new Date(2026, 11, 28, 0, 5).getTime(), today)).toBe('00:05')
})
test('final answers show their time, the newest text also how long ago', () => {
  const at = (minutes: number) => new Date(Date.now() - minutes * 60000).toISOString()
  const rows = [
    { k: 'prompt', pos: 1, ts: at(60), text: 'Build it' }, { k: 'text', pos: 2, ts: at(59), text: 'Looking' },
    { k: 'tool', pos: 3, ts: at(58), id: 't', name: 'Read' }, { k: 'text', pos: 4, ts: at(50), text: 'Built' },
    { k: 'prompt', pos: 5, ts: at(20), text: 'Test it' }, { k: 'text', pos: 6, ts: at(12), text: 'Tested' },
  ] as unknown as Row[]
  const html = renderToStaticMarkup(<Messages rows={rows} inserts={[]} matched={new Map()} pending={false} blocked={false} query="" busy={false} />)
  expect(html.match(/answer-when/g)).toHaveLength(2)
  expect(html.match(/12m ago<\/time>/g)).toHaveLength(1)
})
test('a sent picture is fetched anew once the call has its result', () => {
  const call: Row = { k: 'tool', pos: 1, ts: '2026-12-28T21:57:04Z', text: '', id: 't1', name: 'SendUserFile', input: '{"files":["/w/sign.png"]}' }
  const html = (rows: Row[]) => renderToStaticMarkup(
    <Messages rows={rows} inserts={[]} matched={new Map()} pending={false} blocked={false} busy={false} query="sid=a" />)
  expect(html([call])).toMatch(/sign\.png/)
  expect(html([call])).not.toMatch(/sent=1/)
  expect(html([call, { k: 'result', pos: 2, ts: '2026-12-28T21:57:40Z', text: 'delivered', id: 't1' }])).toMatch(/sent=1/)
})
