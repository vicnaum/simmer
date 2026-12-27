import { describe, expect, it } from 'vitest'
import { activity, groupActivity, isUnread } from './unread'
import type { Session } from './types'

const row = (fields: Partial<Session>) =>
  ({ key: 'a', cli: 'claude', running: true, status: 'idle', last_real: 1000, last_activity: 2000, ...fields }) as Session

describe('unread glow', () => {
  it('glows when Claude answered after you last looked', () => {
    expect(isUnread(row({}), {}, false)).toBe(true)
    expect(isUnread(row({}), { a: 999 }, false)).toBe(true)
    expect(isUnread(row({}), { a: 1001 }, false)).toBe(false)
  })
  it('ignores keep-warm pings: only the last real answer counts', () => {
    expect(isUnread(row({ last_real: 500, last_activity: 5000 }), { a: 600 }, false)).toBe(false)
  })
  it('not while open, working, waiting for you, or for agent-only sessions', () => {
    expect(isUnread(row({}), {}, true)).toBe(false)
    expect(isUnread(row({ status: 'busy' }), {}, false)).toBe(false)
    expect(isUnread(row({ status: 'waiting' }), {}, false)).toBe(false)
    expect(isUnread(row({ in_flight: true }), {}, false)).toBe(false)
    expect(isUnread(row({ agent_only: true }), {}, false)).toBe(false)
  })
  it('a closed session still glows, a session never answered does not', () => {
    expect(isUnread(row({ running: false, status: 'closed' }), {}, false)).toBe(true)
    expect(isUnread(row({ last_real: null }), {}, false)).toBe(false)
  })
  it('codex sessions use their last activity', () => {
    expect(isUnread(row({ cli: 'codex', last_real: null, last_activity: 3000 }), { a: 2500 }, false)).toBe(true)
  })
})

describe('report aware sessions', () => {
  const attention = { rule: 500, answer: 800, work: 1000 }
  const session = row({ attention })
  it('keeps the user answer through newer mail and only shows the dot after that answer was seen', () => {
    expect(activity(session, { a: 799 }, false)).toBe('unread')
    expect(activity(session, { a: 800 }, false)).toBe('quiet')
    expect(activity(session, { a: 1000 }, false)).toBe('')
    expect(activity(session, {}, true)).toBe('')
    expect(activity({ ...session, failed: 'limit' }, {}, false)).toBe('')
    expect(activity({ ...session, status: 'waiting' }, {}, false)).toBe('')
    expect(activity({ ...session, cli: 'codex' }, { a: 999 }, false)).toBe('unread')
    expect(activity({ ...session, attention: undefined }, { a: 999 }, false)).toBe('unread')
  })
  it('shows a new report, user task or question even mid turn, and excludes decisions', () => {
    for (const kind of ['ask', 'todo', 'report', 'decision'] as const) {
      const asks = [{ kind, status: 'open', ts: 1100 }] as Session['asks']
      expect(activity({ ...session, asks, in_flight: true }, { a: 1000 }, false)).toBe(kind === 'decision' ? '' : 'unread')
    }
  })
  it('folds inherit the strongest signal except from an open session or permission dialog', () => {
    const data = { sessions: { a: session, b: { ...session, key: 'b', sid: 'second' } } }
    const st = { data, seen: { a: 900 }, selected: '' }
    expect(groupActivity(['a', 'b'], st)).toBe('unread')
    expect(groupActivity(['a', 'b'], { ...st, selected: 'second' })).toBe('quiet')
    expect(groupActivity(['b'], { ...st, data: { ...data, dialogs: [{ sid: 'second' }] } })).toBe('')
  })
})
