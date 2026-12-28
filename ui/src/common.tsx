import { useEffect, useState } from 'react'
import { ago, now, mmss, dur, shortTime } from './format'
import { load, save, useStore } from './store'
import type { Session } from './types'

export function useClock(period = 1000) {
  const [, tick] = useState(0)
  useEffect(() => {
    const id = setInterval(() => tick((v) => v + 1), period)
    return () => clearInterval(id)
  }, [period])
  return now()
}
/** When something was said: today's time, else with the date. `since` adds how long ago that was. ts in milliseconds or ISO. */
export function When({ ts, since, className = 'label' }: { ts: string | number; since?: boolean; className?: string }) {
  useClock(30000)
  if (!ts) return null
  const past = ago(new Date(ts).getTime() / 1000) + ' ago'
  return (
    <time className={className} data-tip={new Date(ts).toLocaleString() + (since ? '' : ' · ' + past)}>
      {shortTime(ts)}{since && ' · ' + past}
    </time>
  )
}
export function Countdown({ until, expire }: { until: number; expire?: () => void }) {
  const left = until - useClock()
  useEffect(() => {
    if (left <= 0) expire?.()
  }, [left, expire])
  return (
    <span className="warm" data-tip="Time until the context cache goes cold" data-warm={until}>
      {left > 0 ? mmss(left) : 'cold'}
    </span>
  )
}
export function Elapsed({ started, ended }: { started?: number; ended?: number }) {
  const time = useClock()
  if (!started) return null
  const seconds = Math.max(0, (ended || time) - started)
  return (
    <time className="running-time" data-tip="Elapsed time">
      {seconds >= 3600 ? dur(seconds) : mmss(seconds)}
    </time>
  )
}
export function AccountPill({ s }: { s: Session }) {
  if (!s.account || (s.account === 'a' && !s.account_history?.length)) return null
  const letter = s.account.toUpperCase()
  return <span className="tag tag-account" aria-label={'Claude account ' + letter} data-tip={'Claude account ' + letter}>{letter}</span>
}
export function AgentPill({ s }: { s: Session }) {
  if (s.agent)
    return (
      <span className="agent-pill" data-tip={'Agent chat: ' + s.agent}>
        {s.agent}
      </span>
    )
  const title = s.agent_was_owner
    ? 'Now held by session ' + s.agent_was_owner
    : 'No session currently holds this name'
  return s.agent_was ? (
    <span className="agent-pill agent-was" data-tip={s.agent_was + ' · ' + title}>
      was {s.agent_was}
    </span>
  ) : null
}
const statusLabels: Record<string, string> = {
  failed: 'stopped by an error',
  busy: 'Working',
  waiting: 'Waiting for you',
  idle: 'Open and idle',
  shell: 'Running a background shell',
  closed: 'Closed',
}
export function StatusDot({ status }: { status: string }) {
  return <span className={'dot ' + status} data-tip={statusLabels[status] || status} />
}
export function Chev({ open, caret }: { open: boolean; caret?: boolean }) {
  return (
    <svg
      className={'chev ' + (open ? 'open ' : '') + (caret ? 'caret' : '')}
      viewBox="0 0 14 14"
      aria-hidden="true"
    >
      <path
        d="M5 3l4 4-4 4"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  )
}
export function drawer(drawer: boolean, focus = true) {
  useStore.setState({ drawer })
  if (focus)
    requestAnimationFrame(() =>
      document.querySelector<HTMLElement>(drawer ? '.drawer-close' : '.menu-btn')?.focus(),
    )
}
export function Menu({ short = false }) {
  const open = useStore((s) => s.drawer)
  return (
    <button
      className="menu-btn"
      data-tip="Browse your projects and sessions (⌘K to search)"
      aria-label="Open session list"
      aria-controls="session-list"
      aria-expanded={open}
      onClick={() => drawer(true)}
    >
      {short ? '☰' : '☰ sessions'}
    </button>
  )
}
export function Warnings() {
  const warnings = useStore((s) => s.data?.warnings)
  return warnings?.map((w, i) => (
    <div className="notice" role="status" key={i}>
      {w}
    </div>
  ))
}
export function href(s: Session) {
  return '#' + encodeURIComponent(s.key || s.sid).replace(/^codex%3A/, 'codex:')
}
export function resize(side?: 'left' | 'right') {
  const key = side ? 'sess.chat-width' : 'sess.sidew'
  const element = () => document.getElementById(side ? 'main' : 'app')!
  const set = (width: number) => {
    const w = side
      ? Math.min(element().clientWidth, Math.max(520, Math.round(width)))
      : Math.max(240, Math.min(Math.round(width), Math.floor(innerWidth * 0.7)))
    element().style.setProperty(side ? '--chat-width' : '--sidew', w + 'px')
    save(key, w)
  }
  const reset = () => {
    element().style.removeProperty(side ? '--chat-width' : '--sidew')
    save(key, null)
  }
  const direction = side === 'left' ? -1 : 1
  const width = () => document.querySelector<HTMLElement>('.conv-in')!.clientWidth
  let start = 0,
    x = 0
  return {
    onDoubleClick: reset,
    onPointerDown(e: React.PointerEvent) {
      if (e.button !== 0) return
      e.preventDefault()
      e.currentTarget.setPointerCapture(e.pointerId)
      e.currentTarget.classList.add(side ? 'dragging' : 'on')
      start = side ? width() : 0
      x = e.clientX
    },
    onPointerMove(e: React.PointerEvent) {
      if (e.currentTarget.hasPointerCapture(e.pointerId))
        set(side ? start + direction * 2 * (e.clientX - x) : e.clientX)
    },
    onLostPointerCapture(e: React.PointerEvent) {
      e.currentTarget.classList.remove(side ? 'dragging' : 'on')
    },
    onKeyDown(e: React.KeyboardEvent) {
      if (!side || !['ArrowLeft', 'ArrowRight', 'Enter', ' '].includes(e.key)) return
      e.preventDefault()
      if (e.key.startsWith('Arrow')) set(width() + direction * (e.key === 'ArrowRight' ? 40 : -40))
      else reset()
    },
  }
}
export function initWidths() {
  const w = load('sess.sidew', 0),
    chat = load('sess.chat-width', 900)
  if (w)
    document
      .getElementById('app')!
      .style.setProperty('--sidew', Math.max(240, Math.min(w, Math.floor(innerWidth * 0.7))) + 'px')
  if (Number.isFinite(chat))
    document.getElementById('main')!.style.setProperty('--chat-width', Math.max(520, chat) + 'px')
}
