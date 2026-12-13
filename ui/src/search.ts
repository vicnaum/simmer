import type { Row } from './types'

export type SearchTarget = {
  key: string
  sid: string
  pos: number
  who: 'user' | 'assistant'
}

export type SearchHit = SearchTarget & {
  ts: string | null
  snippet: { t: string; hit: boolean }[]
  more: number
}

export type SearchReply = {
  results: SearchHit[]
  indexing: { done: number; total: number } | null
  meaning: boolean
}

export type HistoryWindow = {
  rows: Row[]
  start: number
  end: string
  at_latest: boolean
  replace?: boolean
}

export function searchHref(hit: SearchTarget) {
  return '#search/' + [hit.key, hit.sid, hit.pos, hit.who].map(encodeURIComponent).join('/')
}

export function parseSearchHref(hash: string): SearchTarget | undefined {
  const match = /^#search\/([^/]+)\/([^/]+)\/(\d+)\/(user|assistant)$/.exec(hash)
  if (!match) return
  const pos = Number(match[3])
  if (!Number.isSafeInteger(pos)) return
  try {
    return {
      key: decodeURIComponent(match[1]),
      sid: decodeURIComponent(match[2]),
      pos,
      who: match[4] as SearchTarget['who'],
    }
  } catch {
    return
  }
}

export function leadWithMatch(parts: SearchHit['snippet']) {
  const match = parts.findIndex((part) => part.hit)
  if (match <= 0) return parts
  const prefix = Array.from(parts.slice(0, match).map((part) => part.t).join(''))
  if (prefix.length <= 20) return parts
  return [{ t: '…' + prefix.slice(-20).join(''), hit: false }, ...parts.slice(match)]
}

export function historyURL(hit: SearchTarget, page: 'initial' | 'before' | 'after', window?: HistoryWindow) {
  const params = new URLSearchParams({ sid: hit.sid, around: String(hit.pos), limit: '250' })
  if (page === 'before' && window) params.set('before', String(window.start))
  if (page === 'after' && window) params.set('after', window.end)
  return '/api/transcript?' + params
}

export function mergeHistory(
  existing: HistoryWindow | undefined,
  reply: HistoryWindow,
  page: 'initial' | 'before' | 'after',
): HistoryWindow {
  if (!existing || page === 'initial' || reply.replace) return reply
  if (page === 'before') {
    return {
      ...existing,
      start: reply.start,
      rows: [...reply.rows, ...existing.rows],
    }
  }
  return {
    ...reply,
    start: existing.start,
    rows: [...existing.rows, ...reply.rows],
  }
}
