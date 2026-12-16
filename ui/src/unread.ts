import { useEffect } from 'react'
import { load, save, useStore, resolve } from './store'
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

/** When Claude last answered for real: keep-warm pings don't count (Codex has none). */
export function answeredAt(s: Session) {
  return (s.cli === 'codex' ? s.last_activity : s.last_real) || 0
}

export function isUnread(s: Session | undefined, seen: Record<string, number>, selected: boolean) {
  // Only sessions you take part in: agent-only ones (started and driven by agents) never glow.
  if (!s || selected || s.agent_only) return false
  if (s.in_flight || (s.running && (s.status === 'busy' || s.status === 'waiting'))) return false
  const answered = answeredAt(s)
  return answered > Math.max(seen[s.key] || 0, since)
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

/** Whether any of these sessions has an unread answer (for collapsed projects and folds). */
export function anyUnread(keys: string[] | undefined, st: { data?: { sessions: Record<string, Session> }; seen: Record<string, number>; selected: string }) {
  if (!keys?.length || !st.data) return false
  return keys.some((k) => {
    const s = st.data!.sessions[k]
    return isUnread(s, st.seen, !!s && (st.selected === k || st.selected === s.sid))
  })
}
