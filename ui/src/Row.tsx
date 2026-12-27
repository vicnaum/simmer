import { activity } from './unread'
import { openCount, useAsks } from './questions'
import { Name } from './Menus'
import { stick, menu, keep } from './controls'
import { startDrag } from './drag'
import { Price } from './Price'
import { memo, useState, useLayoutEffect, useRef } from 'react'
import { useStore } from './store'
import { ago, namedBy, now, k, lvl, usd, warmPerDay } from './format'
import { StatusDot, AccountPill, AgentPill, Countdown, Chev, drawer, href } from './common'
import { stuck, working } from './layout'
import { modelLabel } from './Settings'
import type { Session } from './types'

const tagTips: Record<string, string> = {
  agent: 'Started by an agent',
  codex: 'OpenAI Codex session',
  term: 'Open in a terminal',
  archived: 'Archived session',
  parked: 'Parked session',
}

export function Stick({ s }: { s: Session }) {
  const busy = useStore((state) => state.busy['stick:' + s.key])
  const label = s.stuck_warm ? 'Unstick warm' : s.stick_waiting ? 'Cancel scheduled stick' : 'Stick warm'
  const daily = warmPerDay(s)
  const estimate = daily ? ' About ' + usd(daily, s.account) + ' per day.' : ''
  const explanation = 'Simmer sends small pings to keep the context cached, so the next message costs less.'
  const tip = s.stuck_warm
    ? 'Kept warm. ' + explanation + estimate + ' Click to stop.'
    : s.stick_waiting
      ? 'Keep warm after your next message.' + estimate + ' Click to cancel.'
      : 'Keep warm. ' + explanation + estimate
  return (
    <button
      className={'stick-button' + (busy ? ' control-pending' : '')}
      aria-busy={busy || undefined}
      disabled={busy}
      onClick={() => stick(s)}
      aria-pressed={!!(s.stuck_warm || s.stick_waiting)}
      aria-label={label}
      data-tip={tip}
    >
      {busy ? (
        <span className="control-spinner" aria-hidden="true" />
      ) : (
        <svg
          className="warm-pot"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <path d="M5 11h14v6a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3v-6Zm-3 2h3m14 0h3M4 10h16M9 7c-2-2 2-2 0-5m6 5c-2-2 2-2 0-5" />
        </svg>
      )}
    </button>
  )
}
export function QuietDot() {
  const tip = 'Worked on without you. Nothing for you yet'
  return <span className="quiet-dot" aria-label={tip} data-tip={tip} />
}
/** Questions and tasks on a session row or a collapsed project. */
export function AskCount({ n, todos }: { n: number; todos: number }) {
  return (
    <span className="ask-count" data-tip={`${n - todos} question${n - todos === 1 ? '' : 's'}, ${todos} to-do${todos === 1 ? '' : 's'}`}>
      {n}
    </span>
  )
}
function Cache({ s }: { s: Session }) {
  const [expired, setExpired] = useState(0)
  if (s.warm_until > now() && s.warm_until !== expired)
    return <Countdown until={s.warm_until} expire={() => setExpired(s.warm_until)} />
  return s.last_activity ? (
    <span
      className="seen"
      data-tip={'Cache cold · last active ' + new Date(s.last_activity * 1000).toLocaleString()}
    >
      {ago(s.last_activity)} ago
    </span>
  ) : s.ctx ? (
    'cold'
  ) : null
}

/** What keeps a working session busy besides its own turn. */
function doing(s: Session) {
  const tasks = (s.pending || []).join(' · ')
  return tasks || (s.status === 'shell' ? 'background shell' : '')
}

type Props = {
  branch: string
  kid: boolean
  waiting: boolean
  count: number
  busy: number
  need: number
  failed: number
  open: boolean
  foldable: boolean
  flat?: boolean
  toggle: (key: string, open: boolean) => void
}
export const SessionRow = memo(function SessionRow({
  branch,
  kid,
  waiting,
  count,
  busy,
  need,
  failed,
  open,
  foldable,
  flat,
  toggle,
}: Props) {
  const s = useStore((state) => state.data?.sessions[branch])
  const selected = useStore((state) => state.selected === branch || state.selected === s?.sid)
  const unread = useStore((state) => !kid && !waiting && activity(s, state.seen, selected)) // workers under a lead never glow
  const marks = useAsks((st) => st.marks)
  const todos = useStore((st) => (kid ? 0 : openCount(s, marks, st.local, 'todo')))
  const asks = useStore((st) => (kid ? 0 : openCount(s, marks, st.local)))
  const moving = useStore((st) => st.busy['move-project:' + branch])
  const keeping = useStore((st) => st.busy['keep:' + branch])
  const showTask = useStore((st) => st.prefs.onlyWorking)
  const broken = !!s && !waiting && stuck(s)
  const project = useStore((st) => flat && s ? st.data?.projects[s.cwd]?.name : undefined)
  const node = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const el = node.current
    return () => {
      if (
        !el ||
        !el.isConnected ||
        useStore.getState().data?.sessions[branch] ||
        !el.closest('aside:is(:hover,:focus-within)')
      )
        return
      const rect = el.getBoundingClientRect()
      if (!rect.height || rect.bottom < 0 || rect.top > innerHeight) return
      const ghost = el.cloneNode(true) as HTMLElement
      ghost.inert = true
      ghost.removeAttribute('data-sid')
      Object.assign(ghost.style, {
        position: 'fixed',
        margin: 0,
        top: rect.top + 'px',
        left: rect.left + 'px',
        width: rect.width + 'px',
        zIndex: 6,
      })
      document.body.append(ghost)
      ghost.animate([{ opacity: 1 }, { opacity: 0 }], 150)
      setTimeout(() => ghost.remove(), 150)
    }
  }, [branch])
  if (!s) return null
  const pct = s.ctx && s.window ? Math.min(100, Math.round((s.ctx / s.window) * 100)) : null
  const tags = [
    s.agent_only ? 'agent' : '',
    s.cli === 'codex' ? 'codex' : s.running && s.kind !== 'bg' ? 'term' : '',
    s.state === 'done' ? 'archived' : s.state !== 'active' ? s.state : '',
  ].filter(Boolean)
  const task = showTask && working(s) && doing(s)
  const tip = [
    s.claude_name ? 'Claude name: ' + s.claude_name : '',
    s.claude_names?.length ? 'related forks: ' + s.claude_names.join(' · ') : '',
    s.named_by ? namedBy(s) + (s.orig_title ? ' (was: ' + s.orig_title + ')' : '') : '',
  ]
    .filter(Boolean)
    .join('\n')
  const age = s.last_human_at ? Math.max(0, Math.floor((now() - s.last_human_at) / 3600)) : null
  const tone = s.stuck_warm
    ? s.warm_until > now()
      ? [4, 8, 16, 24, 30, 35].filter((t) => (age || 0) >= t).length
      : 'cold'
    : undefined
  const stopped = failed > 0 && <span className="needs stuck" data-tip="Workers an error stopped, or that Claude moved to a weaker model: open the list to see them">{failed} with a problem</span>
  const workers = count > 0 && [
    count + (count === 1 ? ' worker' : ' workers'),
    busy ? busy + ' busy' : '',
    need ? need + (need === 1 ? ' needs you' : ' need you') : '',
  ].filter(Boolean).join(' · ')
  return (
    <div
      ref={node}
      aria-busy={moving || undefined}
      draggable={!moving}
      onDragStart={(e) => startDrag(e, s, kid)}
      onContextMenu={(e) => menu(e, { session: s.key })}
      className={['item', !s.running && 'closed', selected && 'sel', kid && 'kid', broken ? 'failed' : waiting ? 'waits' : unread === 'unread' && 'unread'].filter(Boolean).join(' ')}
      data-sid={s.sid}
      data-branch={s.key}
      data-stick-tone={tone}
      data-tip={
        tone === 'cold'
          ? 'Stuck warm, but its cache went cold (nothing pinged it in time, e.g. after a restart). The next message re-reads the context; keepalive keeps it warm again after that.'
          : undefined
      }
      onClick={(e) => {
        if ((e.target as Element).closest('button,.star') || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)
          return
        e.preventDefault()
        drawer(false, false)
        location.hash = href(s)
      }}
    >
      <span className="dotcell">
        {pct == null ? (
          <span className="cbar nobar" />
        ) : (
          <span className="cbar" data-tip={'context ' + k(s.ctx) + ' of ' + k(s.window) + ' (' + pct + '%)'}>
            <i className={lvl(pct)} style={{ height: Math.max(pct, 4) + '%' }} />
          </span>
        )}
        <StatusDot status={broken ? 'failed' : s.running ? s.status : 'closed'} />
      </span>
      <div>
        <div className="t">
          <Name where="row:" row={s}>
            <a href={href(s)} data-sid={s.sid} data-tip={tip ? s.title + '\n' + tip : s.title} draggable={false}>
              {moving && (
                <>
                  <span className="control-spinner" aria-hidden="true" />
                  <span className="sr-only">Moving to project… </span>
                </>
              )}
              {s.title}
            </a>
          </Name>
        </div>
        <div className="sub">
          <span className="session-tags">
            <AccountPill s={s} />
            {tags.map((tag) => (
              <span key={tag} className={'tag tag-' + tag} data-tip={tagTips[tag] || tag}>
                {tag}
              </span>
            ))}
            <AgentPill s={s} />
          </span>
          <span className="prompt-preview">
            {project && <strong data-tip={s.cwd}>{project} · </strong>}
            {s.started_by && s.role === 'session' ? 'started by ' + s.started_by + ' · ' : ''}
            {task || s.last_prompt}
          </span>
        </div>
      </div>
      <div className="r">
        <div className="potcell">
          {s.cli === 'claude' && <Stick s={s} />}
          {s.stuck_warm && (
            <span className="stick-age" data-tip="Hours since your last message">
              {age == null ? '-' : age + 'h'}
            </span>
          )}
        </div>
        <div className="meta">
          <div className="m1">
            {waiting && (
              <>
                <span className="needs" data-tip="Waiting for your input">needs you</span>{' '}
              </>
            )}
            {broken && (
              <span className="needs stuck" data-tip={s.failed ? s.failed_text || 'An error ended its last turn' : "Claude's safeguards moved it from " + modelLabel(s.downgraded!.from) + ' to a weaker model'}>
                {s.failed ? { context: 'full', limit: 'limit', login: 'logged out', flagged: 'flagged', error: 'error' }[s.failed] : modelLabel(s.downgraded!.to)}
              </span>
            )}
            {unread === 'quiet' && <QuietDot />}
            {asks > 0 && <AskCount n={asks} todos={todos} />}
            {!kid && !s.agent_only && (
              <span
                className={'star ' + (s.kept ? 'on' : '') + (keeping ? ' control-pending' : '')}
                aria-disabled={!!keeping}
                role="button"
                tabIndex={0}
                onClick={() => keep(s)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    void keep(s)
                  }
                }}
                data-tip={s.kept ? 'Unstar session' : 'Star session'}
              >
                {keeping ? <span className="control-spinner" aria-hidden="true" /> : s.kept ? '★' : '☆'}
              </span>
            )}
            {!s.stuck_warm && s.hold_until > now() && (
              <>
                <span
                  className="tag"
                  data-tip={
                    'warm until ' +
                    new Date(s.hold_until * 1000).toLocaleTimeString([], {
                      hour: '2-digit',
                      minute: '2-digit',
                      hourCycle: 'h23',
                    })
                  }
                >
                  held
                </span>{' '}
              </>
            )}
            {s.ctx ? k(s.ctx) : ''}
          </div>
          <div className="m2">
            <span className="cc">
              <Cache s={s} />
            </span>
            <Price s={s} />
          </div>
        </div>
      </div>
      {workers && (foldable ? (
        <button className="fam" data-tip={open ? 'Fold these workers into the summary' : 'Show the workers under this session'}
          aria-expanded={open} onClick={() => toggle(branch, !open)}>
          <Chev open={open} /> {workers}{stopped}
        </button>
      ) : (
        <span className="fam worker-count" data-tip="Workers belonging to this session">
          {workers}{stopped}
        </span>
      ))}
    </div>
  )
})
