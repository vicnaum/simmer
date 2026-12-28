import { draft } from './drafts'
import { FileChip } from './Outgoing'
import { DistillSetup, DistillLive, useLive, useDistillResult } from './Distill'
import { Name, MoreActions } from './Menus'
import { DockPanel, DockButtons } from './Panels'
import { Settings } from './Settings'
import { Dialogs } from './Dialogs'
import { PlanCard } from './PlanCard'
import { Composer, SendButtons } from './Composer'
import { EditBar } from './EditMode'
import { useState, type ReactNode } from 'react'
import { useShallow } from 'zustand/react/shallow'
import { useStore } from './store'
import { StatusDot, Menu, href, Warnings, AccountPill, AgentPill, Chev, Countdown } from './common'
import { namedBy, now, usd, k, lvl, fmtTime, warmPerDay } from './format'
import { Price } from './Price'
import { perform, post } from './actions'
import { leftoverWork } from './controls'
import type { Session } from './types'

function Relations({ s }: { s: Session }) {
  const parent = useStore((state) => state.data?.sessions[s.parent])
  const origin = useStore((state) =>
    s.forked_from ? state.data?.sessions[s.forked_from] || state.data?.sessions['codex:' + s.forked_from] : undefined,
  )
  const kids = useStore(
    useShallow((state) => Object.values(state.data!.sessions).filter((r) => r.role === 'worker' && r.parent === s.key)),
  )
  const [open, setOpen] = useState(false)
  const running = kids
    .filter((x) => x.running)
    .sort((a, b) => Number(b.status === 'busy') - Number(a.status === 'busy'))
  const stopped = kids.filter((x) => !x.running)
  const link = (x: Session) => (
    <span className="worker-link" key={x.key}>
      <StatusDot status={x.running ? x.status : 'closed'} />
      <a href={href(x)}>
        {x.agent || x.title}
        <span className="sr-only"> ({x.running ? x.status : 'closed'})</span>
      </a>
    </span>
  )
  const forked = s.account_history?.length ? s.account_history.map((move) => (
    <span key={move.at} className="smeta">
      continued from {origin && move.sid !== s.sid ? <a href={href(origin)}>{move.title}</a> : move.title || move.sid.slice(0, 8)} on {move.account.toUpperCase()}
    </span>
  )) : s.forked_from && (
    <span className="smeta">forked from {origin ? <a href={href(origin)}>{origin.title}</a> : 'another session'}</span>
  )
  if (!parent && !s.started_by && !kids.length) return forked || null
  return (
    <>
      {forked}
      <span className="smeta">
        {parent ? (
          <>
            {s.role === 'worker' ? 'worker of ' : 'started by '}
            <a href={href(parent)}>{parent.title}</a>
          </>
        ) : s.started_by ? (
          'started by ' + s.started_by
        ) : (
          ''
        )}
        {(parent || s.started_by) && kids.length > 0 ? ' · ' : ''}
        {running.length > 0 && (
          <>
            workers: <span className="worker-links">{running.map(link)}</span>{' '}
          </>
        )}
        {stopped.length > 0 && (
          <>
            <button
              className="worker-fold-toggle"
              data-tip={
                open ? 'Hide stopped workers for this session' : 'Show the stopped workers and their conversations'
              }
              aria-expanded={open}
              onClick={() => setOpen(!open)}
            >
              <Chev open={open} /> {stopped.length} stopped
            </button>
            {open && <span className="worker-fold-list">{stopped.map(link)}</span>}
          </>
        )}
      </span>
    </>
  )
}
function WarmFact({ s }: { s: Session }) {
  const [cold, setCold] = useState(false)
  const warm = s.warm_until > now() && !cold
  return warm ? (
    <>
      <Countdown key={s.warm_until} until={s.warm_until} expire={() => setCold(true)} /> warm · next ≈
      {usd(s.cost.turn_warm, s.account)}
    </>
  ) : (
    <>cold · next ≈{usd(s.cost.turn_cold, s.account)}</>
  )
}
function Facts({ s }: { s: Session }) {
  const facts: ReactNode[] = []
  if (s.ctx && s.window) {
    const pct = Math.min(100, Math.round((s.ctx / s.window) * 100))
    facts.push(
      <>
        <span className="hbar" data-tip={pct + '% of the context window used'}>
          <i className={lvl(pct)} style={{ width: pct + '%' }} />
        </span>{' '}
        {k(s.ctx)} / {k(s.window)} ({pct}%)
      </>,
    )
  }
  if (s.cli !== 'codex' && s.ctx && s.cost) facts.push(<WarmFact key={s.warm_until} s={s} />)
  if (s.api_cost) facts.push(<Price s={s} mode="branch" />, <Price s={s} mode="current" />)
  if (s.stuck_warm)
    facts.push(
      <span className="stick-fact">
        stuck warm ·{' '}
        {s.last_human_at
          ? Math.max(0, Math.floor((now() - s.last_human_at) / 3600)) + ' h since your last message'
          : 'no message yet'}{' '}
        · ~{usd(warmPerDay(s), s.account)}/day
      </span>,
    )
  else if (s.stick_waiting) facts.push('will stick warm after your next message')
  else if (s.hold_until > now())
    facts.push(
      <time className="warm" data-tip={fmtTime(s.hold_until * 1000)}>
        warm until{' '}
        {new Date(s.hold_until * 1000).toLocaleTimeString([], {
          hour: '2-digit',
          minute: '2-digit',
          hourCycle: 'h23',
        })}
      </time>,
    )
  const perms: Record<string, string> = {
    bypassPermissions: 'skip permissions',
    acceptEdits: 'accept edits',
    plan: 'plan mode',
    default: 'ask',
  }
  if (s.perm) facts.push(perms[s.perm] || s.perm)
  if (!s.running) facts.push('closed')
  else if (s.cli === 'codex' ? s.codex_terminal : s.kind !== 'bg') facts.push('terminal')
  return (
    <div className="sfacts">
      <Settings s={s} />
      {facts.map((f, i) => (
        <span key={i} className="dock-fact">
          {f}
        </span>
      ))}
    </div>
  )
}
function Unlisted() {
  const old = useStore((state) => state.known[state.selected])
  const saved = old && draft(old)
  const branches = useStore(
    useShallow((st) =>
      old && st.data?.sessions[old.key]
        ? [st.data.sessions[old.key]]
        : Object.values(st.data?.sessions || {}).filter((r) => !!old?.lineage && r.lineage === old.lineage),
    ),
  )
  return (
    <>
      <Menu />
      <div className="notice">
        {old ? old.title + ' is' : 'This session is'} no longer in the session list.
        {branches.length > 0 && (
          <>
            {branches.length === 1 ? ' Current branch: ' : ' Related branches: '}
            {branches.map((r) => (
              <a key={r.key} href={href(r)}>
                {r.title} ({r.sid.replace(/^codex:/, '').slice(0, 8)}){' '}
              </a>
            ))}
          </>
        )}
      </div>
      {saved?.text && (
        <div className="composer">
          <div className="composer-editor">
            <textarea aria-label="Draft for unlisted session" value={saved.text} readOnly />
          </div>
        </div>
      )}
      {saved?.attachments.map((a, i) => (
        <FileChip key={i} a={a} />
      ))}
    </>
  )
}
/** Two live copies of one lineage both hold an agent-chat name: messages reach whichever registered last. */
function Twins({ s }: { s: Session }) {
  const t = s.twins
  const busy = useStore((st) => !!st.busy['twins:' + s.key])
  if (!t) return null
  const close = () =>
    perform(s.sid, 'twins:' + s.key, async () => {
      for (const sid of t.older) await post('stop', { sid })
    })
  const many = t.older.length > 1
  return (
    <div className="notice" role="alert">
      {t.older.length + 1} live copies of this session hold the agent-chat name <b>{t.name}</b>, so messages can
      reach the wrong one. Keep the newest ({t.keep.slice(0, 8)}) and close the older {many ? 'ones' : 'one'} (
      {t.older.map((sid) => sid.slice(0, 8)).join(', ')}).{' '}
      <button disabled={busy} onClick={close}>
        Close the older {many ? 'copies' : 'copy'}
      </button>
    </div>
  )
}
function QueuedSlim({ s }: { s: Session }) {
  const q = s.agent_slim
  if (!q) return null
  return (
    <div className="notice" role="status">
      {q.state === 'running' ? 'Slimming' : 'Slim queued'} by {q.by} ({q.mode})
      {q.state !== 'running' && q.reason ? ': ' + q.reason : ''}
      {q.state !== 'running' && s.failed === 'context' && leftoverWork(s) && (
        <div>
          The session is full and can't go on before it is slimmed. Look at what still runs above: if you don't need it,
          stop it there, or{' '}
          <button data-tip="Opens Slim, which names what it would end. Nothing happens before you confirm"
            onClick={() => useStore.setState({ slim: s.sid })}>
            Slim and end it…
          </button>
        </div>
      )}
    </div>
  )
}
export function Dock({ s }: { s?: Session }) {
  const live = useLive(s?.sid || '')
  useDistillResult(s)
  const setup = useStore((st) => !!s && st.setup === s.sid)
  const starting = useStore((st) => !!s && st.busy['distill:' + s.sid])
  return (
    <div className="dock">
      <div className="dock-in" id="dock">
        <Warnings />
        {s && <Twins s={s} />}
        {s && <QueuedSlim s={s} />}
        {s && <DockPanel s={s} leading />}
        {s && <Dialogs s={s} />}
        {s && <PlanCard s={s} />}
        {s && setup && !live && <DistillSetup s={s} />}
        {s && live && <DistillLive key={live.id} s={s} live={live} place="dock" />}
        {s && <EditBar s={s} />}
        {s && !live && !starting && <Composer s={s} />}
        {s ? (
          <div className="dock-section" id="dock-trailing">
            <div className="sbar">
              <Facts s={s} />
              {!live && !starting && (
                <div className="sacts">
                  <SendButtons s={s} />
                  <DockButtons s={s} />
                  <MoreActions s={s} />
                </div>
              )}
            </div>
            <div className="sinfo" id="session-info">
              <Menu short />
              <AccountPill s={s} />
              <span className="stitle" data-tip={s.named_by ? namedBy(s) + ' (was: ' + s.orig_title + ')' : ''}>
                <Name where="dock:" row={s}>
                  <span>{s.title}</span>
                </Name>
              </span>
              <span className="smeta">
                {s.cwd.replace(/^\/Users\/[^/]+/, '~')} · {s.sid.replace(/^codex:/, '').slice(0, 8)}
                {s.state === 'done' ? ' · archived' : ''}
              </span>
              <AgentPill s={s} />
              <Relations s={s} />
              {!!s.distill_sources?.length && (
                <a
                  className="smeta"
                  href={'#distill:' + encodeURIComponent(s.distill_sources[0])}
                  data-tip={
                    'How the latest Smart distill decided what to keep' +
                    (s.distill_sources.length > 1 ? ' (' + s.distill_sources.length + ' distills in this session)' : '')
                  }
                >
                  distill history
                </a>
              )}
            </div>
          </div>
        ) : (
          <Unlisted />
        )}
      </div>
    </div>
  )
}
