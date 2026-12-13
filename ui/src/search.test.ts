import { afterEach, expect, test, vi } from 'vitest'
import { leaveSearchHistory } from './controls'
import { historyURL, leadWithMatch, mergeHistory, parseSearchHref, searchHref, type HistoryWindow } from './search'
import { useStore } from './store'
import type { Row, Session, Snapshot } from './types'

const target = { key: 'branch/%', sid: 'codex:older', pos: 0, who: 'assistant' } as const
const row = (pos: number): Row => ({ pos, ts: '', text: String(pos), k: 'text' })
const centered: HistoryWindow = { rows: [row(100), row(200)], start: 100, end: 'opaque:300', at_latest: false }

afterEach(() => {
  vi.unstubAllGlobals()
  useStore.setState(useStore.getInitialState(), true)
})

test('history links retain the branch and exact source transcript, including byte zero', () => {
  expect(parseSearchHref(searchHref(target))).toEqual(target)
  expect(parseSearchHref('#search/branch/sid/9007199254740993/user')).toBeUndefined()
  expect(parseSearchHref('#search/%/sid/0/user')).toBeUndefined()
})

test('both history page requests keep the original byte anchor and source SID', () => {
  const request = (page: 'initial' | 'before' | 'after') =>
    Object.fromEntries(new URL(historyURL(target, page, centered), 'http://localhost').searchParams)
  const base = { sid: target.sid, around: '0', limit: '250' }
  expect(request('initial')).toEqual(base)
  expect(request('before')).toEqual({ ...base, before: '100' })
  expect(request('after')).toEqual({ ...base, after: 'opaque:300' })
})

test('prepending retains the forward cursor, appending retains the earliest cursor', () => {
  const older = { rows: [row(50)], start: 0, end: 'opaque:100', at_latest: true }
  const newer = { rows: [row(300)], start: 300, end: 'opaque:400', at_latest: true }
  const history = mergeHistory(mergeHistory(centered, older, 'before'), newer, 'after')
  expect(history).toEqual({ ...newer, rows: [row(50), row(100), row(200), row(300)], start: 0 })
  const replaced = { ...newer, end: 'new-generation:400', replace: true }
  expect(mergeHistory(history, replaced, 'after')).toBe(replaced)
})

test('jumping to latest uses the current branch and keeps its live conversation state and draft', () => {
  const replaceState = vi.fn()
  vi.stubGlobal('history', { replaceState })
  const current = { key: target.key, sid: 'codex:current' } as Session
  const conversations = { [current.sid]: { ...centered, end: 'live:7', generation: 1 } }
  const drafts = { [current.key]: 3 }
  useStore.setState({
    searchHit: target, selected: target.key,
    data: { sessions: { [current.key]: current } } as Snapshot,
    conversations, draftRevision: drafts,
  })
  leaveSearchHistory({ key: 'unrelated' } as Session)
  expect(replaceState).not.toHaveBeenCalled()
  leaveSearchHistory(current)
  expect(replaceState).toHaveBeenCalledWith(null, '', '#branch%2F%25')
  expect(useStore.getState().searchHit).toBeUndefined()
  expect(useStore.getState().conversations).toBe(conversations)
  expect(useStore.getState().draftRevision).toBe(drafts)
})

test('the first highlighted word stays near the start of the one-line snippet', () => {
  const first = { t: 'match', hit: true }
  const tail = { t: ' text', hit: false }
  const parts = [{ t: '🎯'.repeat(30), hit: false }, first, tail]
  expect(leadWithMatch(parts)).toEqual([{ t: '…' + '🎯'.repeat(20), hit: false }, first, tail])
  expect(leadWithMatch([tail])).toEqual([tail])
})
