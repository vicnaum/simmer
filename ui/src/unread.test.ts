import { describe, expect, it } from 'vitest'
import { isUnread } from './unread'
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
