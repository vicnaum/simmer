import { test, expect, vi, afterEach } from 'vitest'
import { draft } from './drafts'
import type { Session } from './types'

afterEach(() => vi.unstubAllGlobals())

test('Continue keeps the branch draft and can recover a legacy copy draft', () => {
  const values = new Map([
    ['sess.branch-draft.original', '{"text":"first"}'],
    ['sess.branch-draft.copy', '{"text":"second"}'],
  ])
  vi.stubGlobal('window', {})
  vi.stubGlobal('localStorage', { getItem: (key: string) => values.get(key) })
  const row = { sid: 'copy', key: 'original', account_history: [{ sid: 'original' }] } as Session
  expect(draft(row).text).toBe('first')
  expect(draft({ ...row, sid: 'next' })).toBe(draft(row))
  expect(draft({ ...row, key: 'empty' }).text).toBe('second')
})
