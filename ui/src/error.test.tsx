import { expect, test } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { Messages } from './Messages'
import type { Row, Session } from './types'

const rows = [
  { k: 'prompt', pos: 1, ts: '', text: 'Build it' },
  { k: 'error', pos: 2, ts: '', text: 'Prompt is too long', api_error: true },
] as unknown as Row[]
const show = (ctx: number, text = 'Prompt is too long') => renderToStaticMarkup(
  <Messages rows={[rows[0], { ...rows[1], text }]} inserts={[]} matched={new Map()} pending={false} blocked={false} query="" busy={false}
    session={{ sid: 's', key: 's', cli: 'claude', status: 'idle', running: true, kind: 'bg', window: 1_000_000, ctx } as Session} />)

test('a full session offers Slim instead of Continue, a slimmed one Continue', () => {
  expect(show(975_000)).toContain('Slim…</button>')
  expect(show(975_000)).not.toContain('Continue</button>')
  expect(show(400_000)).toContain('Continue</button>')
  expect(show(400_000)).not.toContain('Slim…</button>')
  expect(show(975_000, 'API Error: Overloaded')).toContain('Continue</button>')
})
