import { useEffect } from 'react'
import { load, save, useStore, resolve } from './store'
import { stuck } from './layout'
import type { Session } from './types'

// "Unread": Claude finished an answer you haven't looked at yet. Seen times live in this browser only.
const SEEN = 'sess.seen'
const SINCE = 'sess.seen-since'
const KEEP_DAYS = 30

// On the first start nothing is unread: only answers after this moment can be.
let since = load<number>(SINCE, 0)
if (!since && typeof window !== 'undefined') {
  since = Date.now() / 1000
  save(SINCE, since)
}

function directedAt(s: Session) {
  const info = s.attention!
  // Retain a pre-upgrade answer until the user sees it.
  let at = Math.max(info.answer, !info.work && (s.last_real || 0) <= info.rule ? s.last_real || 0 : 0)
  for (const a of s.asks || []) if (a.kind !== 'decision' && a.status === 'open') at = Math.max(at, a.ts)
  return at
}

export function answeredAt(s: Session) {
  if (s.cli === 'codex') return s.last_activity || 0
  return s.attention ? Math.max(directedAt(s), s.attention.work) : s.last_real || 0
}

export function activity(s: Session | undefined, seen: Record<string, number>, selected: boolean) {
  if (!s || selected || s.agent_only || stuck(s) || s.status === 'waiting') return ''
  const last = Math.max(seen[s.key] || 0, since)
  if (s.cli !== 'codex' && s.attention) {
    // A card can arrive between calls. A later background turn cannot bury an unread answer.
    if (directedAt(s) > last) return 'unread'
    return s.attention.work > last ? 'quiet' : ''
  }
  if (s.in_flight || (s.running && s.status === 'busy')) return ''
  return answeredAt(s) > last ? 'unread' : ''
}

export function isUnread(s: Session | undefined, seen: Record<string, number>, selected: boolean) {
  return activity(s, seen, selected) === 'unread'
}

export function markSeen(key: string) {
  const now = Date.now() / 1000
  const old = useStore.getState().seen
  const seen: Record<string, number> = { [key]: now }
  for (const [k, t] of Object.entries(old)) if (k !== key && now - t < KEEP_DAYS * 86400) seen[k] = t
  save(SEEN, seen)
  useStore.setState({ seen })
}

/** Marks the open session as seen: when you open it, when you come back to the window,
 *  and when it answers while you have it in front of you. */
export function useSeenTracker() {
  const key = useStore((st) => resolve(st.data, st.selected)?.key || '')
  const answered = useStore((st) => {
    const s = resolve(st.data, st.selected)
    return s ? answeredAt(s) : 0
  })
  useEffect(() => {
    if (key) markSeen(key) // opening a session is looking at it
  }, [key])
  useEffect(() => {
    if (!key) return
    const mark = () => {
      if (document.visibilityState === 'visible' && document.hasFocus()) markSeen(key)
    }
    mark()
    window.addEventListener('focus', mark)
    document.addEventListener('visibilitychange', mark)
    return () => {
      window.removeEventListener('focus', mark)
      document.removeEventListener('visibilitychange', mark)
    }
  }, [key, answered])
}

/** Green takes precedence over a muted dot in a collapsed project or fold. */
export function groupActivity(keys: string[] | undefined, st: {
  data?: { sessions: Record<string, Session>; dialogs?: { sid: string }[] }
  seen: Record<string, number>
  selected: string
}) {
  if (!keys?.length || !st.data) return ''
  let result = ''
  for (const k of keys) {
    const s = st.data.sessions[k]
    if (!s || st.data.dialogs?.some((d) => d.sid === s.sid)) continue
    const state = activity(s, st.seen, st.selected === k || st.selected === s.sid)
    if (state === 'unread') return state
    if (state) result = state
  }
  return result
}
