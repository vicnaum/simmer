import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test } from 'vitest'
import { Details } from './Usage'
import { setPlanValues } from './format'

test('Claude B weekly report uses its own measured plan value and converts both tables', () => {
  setPlanValues({ b: { ratio: 40.1, week: 23 } })
  const entry = { sid: 'b', project: '/test', share: 1, amount: 401, last_activity: 100 }
  const report = {
    since: 1, resets: 604801, measured: 100, as_of: 100, unit: 'usd', used_pct: 50,
    amount: 401, requests: 1, unpriced_requests: 0,
    projects: [{ ...entry, sessions: [entry] }], sessions: [entry],
  }
  const html = renderToStaticMarkup(<Details provider="claude-b" report={report} status={null} />)
  expect(html).toContain('$11.50 of $23.00')
  expect(html.match(/At API prices: \$401.00 \(40× the subscription value\)/g)).toHaveLength(2)
  expect(html.match(/>\$10.00</g)).toHaveLength(2)
})
