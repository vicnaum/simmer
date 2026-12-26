import { MailOption, useMailOption } from './MailOption'
import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { useStore, save, load, needs } from './store'
import { getSlimEstimate } from './stream'
import { post, report, perform, follow, notice, failure } from './actions'
import { drain, change, type Item } from './delivery'
import { leftoverWork } from './controls'
import { continueWork } from './Menus'
import { k, usd, subPrices, now } from './format'
import { recommend, payback, afterOf, distillGoal, NUDGE_AT, type Place } from './recommend'
import type { Session } from './types'
// The three choices people use most; the rest fold under "More options…".
const main = [
  ['asis', 'As is', 're-read everything'],
  ['strip', 'Strip', 'drop tool output and thinking, every word of the dialogue stays'],
  [
    'trim',
    'Trim dialogue',
    'strip without old agent mail, then two readers delete lines of the agent that are no longer needed; your words all stay, nothing is rewritten. Takes about 2 minutes',
  ],
  ['sdistill', 'Smart distill', 'go through the conversation with Claude and decide what to keep, summarize or drop'],
]
const more = [
  [
    'offload',
    'Strip + offload history',
    'older turns move to files with a pointer, the last prompts stay as they are',
  ],
  ['distill', 'Summarize older part', 'like offload, plus a Haiku-written handoff note of the older part'],
  ['smart', 'Shorten tool results', 'Haiku summarizes large inline text tool results and saves each full result to a file'],
]
const modes = [...main, ...more]
type Choice = { mail?: number; count?: number; ctx: number; cost: number; extra?: number; error?: string; results?: number }
type Estimate = { pending?: boolean; ticket?: string; workspace?: { cwd: string; ticket: string }; reuse?: boolean; copy?: boolean; modes?: Record<string, Choice>; prompts?: number; keep?: number; kept?: number; slims?: number; error?: string }
export function availableMode(mode: string, preview: Estimate) {
  const valid = (name: string) => {
    const option = preview.modes?.[name]
    return option && !option.error && !(name === 'smart' && option.results === 0)
  }
  return valid(mode) ? mode : modes.find(([name]) => valid(name))?.[0] ?? mode
}
export function mergePreview(quick: Estimate | undefined, full: Estimate): Estimate {
  const asis = quick?.modes?.asis
  return asis ? { ...quick, ...full, pending: false, modes: { ...full.modes, asis } } : full
}
/** Prices per token for the recommendation: a cold wake writes the cache, a warm turn reads it. */
function prices(s: Session) {
  return { write: s.ctx > 0 ? s.cost.turn_cold / s.ctx : 0, read: (s.cost.cache_read_per_million || 0) / 1e6 }
}
export function advise(s: Session, place: Place, est: Estimate | undefined, message: string, distill: boolean, mail?: boolean) {
  if (!est?.modes || est.pending) return undefined
  return recommend({
    place, ctx: s.ctx, window: s.window, slims: est.slims ?? 0, modes: est.modes,
    warm: s.running && s.warm_until > now(), message, distill, ...prices(s),
  }, mail)
}
/** Open the Smart distill setup with the default instruction; a message that was waiting becomes the goal. */
export async function openDistill(s: Session, item?: Item) {
  const key = 'sess.distill.goal.' + s.sid
  if (item) {
    save(key, distillGoal(item.text))
    await change(s, item, 'cancel')
  } else if (!load(key, '')) save(key, distillGoal())
  useStore.setState({ setup: s.sid, slim: '' })
}

/** What the box says: a number from 0 to 200, or empty for Simmer's choice. */
export function keepNumber(value: string): number | 'auto' {
  const n = parseInt(value)
  return Number.isNaN(n) ? 'auto' : Math.max(0, Math.min(200, n))
}

export function estimatePlaceholder(est?: Estimate) {
  return !est || est.pending ? 'Estimating…' : '-'
}

export function Slim({
  s,
  item,
  close,
  blocked,
  destination,
}: {
  s: Session
  item?: Item
  close: () => void
  blocked: boolean
  destination?: 'a' | 'b'
}) {
  const { sid } = s
  const account = s.account || 'a'
  const [mode, choose] = useState('asis'),
    [touched, touch] = useState(false),
    [value, set] = useState<string | null>(null), // null: Simmer's own choice, shown once it is known
    [asked, commit] = useState<number | 'auto'>('auto'),
    [est, estimate] = useState<Estimate>()
  const pick = (m: string) => {
    touch(true)
    choose(m)
  }
  const busy = useStore((st) => st.busy[destination ? 'continue-account:' + s.key : 'resume:' + sid])
  const distilling = useStore((st) => !!st.distill[sid]?.active || !!st.busy['distill:' + sid])
  const waiting = useStore((st) => !!destination && !!st.data && needs(s, st.data))
  // Continue never waits for work: it lists what runs and stops it (item 7 of the slim-auto brief).
  const running = destination ? continueWork(s, waiting) : []
  const stopWork = running.length > 0
  useEffect(() => {
    const timer = setTimeout(() => commit(keepNumber(value ?? '')), 400)
    return () => clearTimeout(timer)
  }, [value])
  useEffect(() => {
    let live = true
    estimate(undefined)
    async function load() {
      let quick: Estimate | undefined
      try {
        if (destination) {
          quick = await post<Estimate>('continue-account', {
            sid, account, target: destination, asis_only: true, ...(stopWork ? { stop_work: true } : {}),
          })
          if (!live) return
          estimate({ ...quick, pending: true })
        }
        const full = await getSlimEstimate<Estimate>(sid, asked)
        if (!live) return
        estimate(mergePreview(quick, full))
      } catch (e) {
        if (live) estimate({ ...quick, error: failure(e) })
      }
    }
    void load()
    return () => {
      live = false
    }
  }, [sid, asked, account, destination, stopWork])
  const keep = asked === 'auto' ? est?.keep ?? 0 : asked
  const quote = item?.quote
  const leftover = !destination && !item && leftoverWork(s)
  const restriction =
    destination
      ? (s.holders || 0) > 1 ? 'Close the other session holder first.' : ''
      : quote && !quote.can_slim
      ? 'Slim is unavailable for this message.'
      : s.running &&
          !leftover &&
          (s.status !== 'idle' || (s.holders || 0) > 1 || s.pending?.length || s.in_flight)
        ? 'Wait until the session is idle to slim it.'
        : ''
  const distillBlock = destination
    ? 'Runs on this account: distill first, then continue'
    : leftover
      ? 'Wait for the background work to finish'
      : distilling
        ? 'A Smart distill is already open'
        : ''
  const place: Place = destination ? 'continue' : item || !s.running ? 'cold' : 'slim'
  const mail = useMailOption(s.sid, est?.modes?.stripmail)
  const advice = useMemo(
    () => advise(s, place, est, item?.text ?? s.last_prompt, !distillBlock && !restriction, mail.checked),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [est, mail.checked, place, item?.text, s.sid, s.ctx, s.running, !distillBlock && !restriction],
  )
  const choice = (m: string): Choice | undefined =>
    m === 'sdistill'
      ? undefined
      : m === 'asis' && quote
        ? { ctx: quote.ctx ?? s.ctx, cost: quote.cost! }
        : (est?.modes?.[mail.mode(m)] ?? (m === 'asis' ? { ctx: s.ctx, cost: s.cost.turn_cold } : undefined))
  const unavailable = (m: string) =>
    m === 'sdistill'
      ? restriction || distillBlock
      : (m !== 'asis' || destination) && (restriction || choice(m)?.error || (m === 'smart' && choice(m)?.results === 0))
  useEffect(() => {
    if (!advice || touched) return
    const preview = est || {}
    choose(advice.mode === 'sdistill' ? advice.mode : availableMode(advice.mode, preview))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [advice])
  const [opened, unfold] = useState(false)
  const folded = more.some(([m]) => m === mode)
  const warm = s.running && s.warm_until > now() && place === 'slim'
  const { write, read } = prices(s)
  const turns = (m: string) => {
    if (!warm || m === 'asis' || !s.ctx) return ''
    const n = payback(s.ctx, afterOf(mail.mode(m), { ctx: s.ctx, modes: est?.modes }), write, read)
    return Number.isFinite(n) ? ' · pays back after about ' + n + ' turns' : ''
  }
  const go = () =>
    perform(sid, destination ? 'continue-account:' + s.key : 'resume:' + sid, async () => {
      if (mode === 'sdistill') {
        await openDistill(s, item)
        return
      }
      if (destination) {
        const selected = useStore.getState().selected
        const current = useStore.getState().data?.sessions[s.key]
        if (current?.sid !== sid || (current.account || 'a') !== account || !est?.ticket)
          throw Error('Session changed. Reopen the account choices.')
        const c = choice(mode)!
        const result = await post<{ sid: string; account: string; fork?: string }>('continue-account', {
          sid, account, target: destination, mode: mail.mode(mode), keep, ticket: est.ticket, trust_ticket: est.workspace?.ticket,
          cold_quote: { ctx: c.ctx, cost: c.cost }, ...(stopWork ? { stop_work: true } : {}),
        })
        if (result.account !== destination || !result.sid) throw Error('Could not verify the account change.')
        if (result.fork) follow({ ...s, account: destination }, result.fork, selected)
        notice(result.sid, 'Continued on Claude ' + destination.toUpperCase() + '.')
        close()
        return
      }
      if (item) {
        await drain(s, mail.mode(mode), keep)
        return
      }
      if (s.running && mode === 'asis') {
        close()
        return
      }
      await slimNow(s, mail.mode(mode), keep, choice(mode)!, leftover)
      close()
    })
  const row = ([m, label, what]: string[]) => {
    if (m === 'strip' && mail.checked) what = 'drop tool output, thinking and older agent mail'
    const c = choice(m)
    return (
      <label key={m} className={'slimrow ' + (mode === m ? 'on' : '')}>
        <input
          type="radio"
          name="slim"
          value={m}
          disabled={busy || !!unavailable(m)}
          checked={mode === m}
          onChange={() => pick(m)}
        />
        <span className="sl">
          {label}{destination && (m !== 'asis' || est?.copy) && m !== 'sdistill' ? ' (fork)' : ''}
          {advice?.mode === m && <span className="hint"> · recommended</span>}
          <br />
          <span className="hint">
            {m === 'sdistill'
              ? distillBlock || what
              : c?.error ||
                (m === 'smart' && c?.results === 0
                  ? 'No large text tool results'
                  : m === 'smart' && c?.results
                    ? what + ' (' + c.results + ' results)'
                    : what)}
            {c && !c.error ? turns(m) : m === 'sdistill' && !distillBlock ? turns(m) : ''}
          </span>
        </span>
        <span className="sp">
          {m === 'sdistill' ? (
            s.ctx > 250_000 ? '≈100-250k after' : 'up to ' + k(s.ctx)
          ) : c && !c.error && Number.isFinite(c.cost) ? (
            k(c.ctx ?? s.ctx) +
            ' · ≈' +
            usd(c.cost, destination ?? account) +
            (c.extra ? ' + ' + usd(c.extra, destination ?? account) + (m === 'trim' ? ' to read it' : ' Haiku') : c.results ? ' + <0.1¢ Haiku' : '')
          ) : estimatePlaceholder(est) === 'Estimating…' ? (
            <>
              <i className="control-spinner" aria-hidden="true" /> Estimating…
            </>
          ) : (
            '-'
          )}
        </span>
      </label>
    )
  }
  return (
    <div className={destination ? 'fork-kinds' : 'card slim'} style={{ background: 'var(--panel)' }}>
      {destination ? (
        <>
          <h2 id="continue-title">Continue on {destination.toUpperCase()}…</h2>
          <p>{s.title} · Claude {account.toUpperCase()} → {destination.toUpperCase()}</p>
          <p className="hint">The first turn on the other account starts cold.{' '}
            {est?.copy
              ? 'Claude ties a session to the account that started it, so every option continues in a copy that belongs to the other account and leaves the original stopped. That shares the conversation, including the files Claude read, with that account.'
              : 'As is keeps the same session ID. All other options create a fork and leave the original stopped.'}{' '} Haiku summaries run on the destination.</p>
          {est?.reuse && <p className="hint">As is reuses the saved job options on Claude {destination.toUpperCase()}.</p>}
        </>
      ) : <h3>{place === 'slim' ? 'Slim' : 'Cold-cache options'}</h3>}
      <div className="hint">
        {!destination && s.running ? 'Slim stops the idle session and opens a smaller fork in the background. ' : ''}Estimates
        show context and cold-cache cost for the next turn.{' '}
        {est?.prompts && est.prompts + ' prompts in this session.'}
      </div>
      {item?.error && <div className="hint">{subPrices(item.error, destination ?? account)}.</div>}
      {restriction && <div className="hint">{restriction}</div>}
      {s.agent_slim && (
        <div className="hint" role="note">
          {s.agent_slim.state === 'running' ? 'Slimming now' : 'A slim is queued'} by {s.agent_slim.by} ({s.agent_slim.mode})
          {s.agent_slim.auto ? ': Simmer slims agent sessions at 90% (Settings).' : '.'}
        </div>
      )}
      {leftover && (
        <div className="leftover" role="note">
          <b>Background work is still running{s.pending?.length ? ': ' + s.pending.join(', ') : ''}.</b> Slimming stops it.
        </div>
      )}
      {stopWork && (
        <div className="leftover" role="note">
          <b>Running now: {running.join(', ')}.</b> Continuing stops it
          {running.some((r) => r.includes('unsent')) ? '; unsent messages go on in the new session' : ''}.
        </div>
      )}
      {est?.error && <div className="err-row">{est.error}</div>}
      <div className="slimrows">
        {main.map((entry) => (
          <Fragment key={entry[0]}>
            {row(entry)}
            {entry[0] === 'strip' && <MailOption option={est?.modes?.stripmail} {...mail} disabled={busy || !!restriction}
              onChange={(value) => { mail.onChange(value); pick('strip') }} />}
          </Fragment>
        ))}
        <details className="slimmore" open={opened || folded} onToggle={(e) => unfold((e.target as HTMLDetailsElement).open)}>
          <summary>More options…</summary>
          {more.map(row)}
        </details>
      </div>
      {advice && (
        <div className="hint slimwhy" role="note">
          Recommended: {modes.find(([m]) => m === advice.mode)?.[1]}. {advice.reason}
        </div>
      )}
      {destination && est?.workspace && (
        <div className="leftover" role="note">
          <b>Trust this folder on Claude {destination.toUpperCase()}?</b>
          <div style={{ overflowWrap: 'anywhere' }}>{est.workspace.cwd}</div>
          Files here can run code. Claude will confirm trust before stopping the original or creating a fork.
        </div>
      )}
      <div className="row">
        <button
          className="primary"
          data-tip={
            mode === 'sdistill'
              ? 'Open the Smart distill setup: type the next goal and press Enter'
              : destination ? 'Continue with this option on Claude ' + destination.toUpperCase() : item ? 'Send your queued draft using the selected option' : 'Reopen this conversation using the selected option'
          }
          disabled={
            busy || item?.editing || blocked || !!unavailable(mode) ||
            (mode !== 'sdistill' && ((!!destination && (!est?.ticket || !!restriction)) || !choice(mode) || (value !== null && keepNumber(value) !== asked)))
          }
          onClick={go}
        >
          {busy
            ? 'Working…'
            : mode === 'sdistill'
              ? 'Smart distill…'
              : destination
                ? (est?.workspace ? 'Trust and continue on ' : stopWork ? 'Stop it and continue on ' : 'Continue on ') + destination.toUpperCase()
                : item ? 'Send' : leftover && mode !== 'asis' ? 'Stop it and slim' : 'Resume'}
        </button>
        <button data-tip={item ? 'Cancel delivery of this queued message' : 'Return to the session before making a change'} disabled={busy} onClick={() => (item ? change(s, item, 'cancel') : close())}>
          Cancel
        </button>
        <label className="hint" hidden={['asis', 'smart', 'sdistill'].includes(mode)}
          data-tip="From there on nothing changes: your words, the answers, tool calls and agent mail. 0 slims everything.">
          Leave the last{' '}
          <input
            id="slim-keep"
            type="text"
            autoComplete="off"
            disabled={busy}
            style={{ width: 56 }}
            inputMode="numeric"
            value={value ?? est?.keep ?? ''}
            placeholder="…"
            onChange={(e) => set(e.target.value)}
            onBlur={() => value !== null && set(keepNumber(value) === 'auto' ? null : String(keepNumber(value)))}
          />{' '}
          prompts untouched{est?.kept ? ' (' + k(est.kept) + ')' : ''}
        </label>
      </div>
    </div>
  )
}

/** Stop the idle session (or wake the closed one) into a slimmer fork, and follow it. */
async function slimNow(s: Session, mode: string, keep: number, c: Choice, leftover: boolean) {
  const selected = useStore.getState().selected
  const r = await post(s.running ? 'slim' : 'resume', {
    sid: s.sid,
    slim: mode,
    keep,
    ...(leftover ? { stop_work: true } : {}),
    cold_quote: { ctx: c.ctx, cost: c.cost },
  })
  report(s.sid, r)
  if (r.fork) follow(s, r.fork, selected)
}

const nudgeKey = (s: Session) => 'sess.slim-nudge.' + (s.lineage || s.key)
/** R2: dismissed at this context, the card stays away until the session grows by 5% of its window (or shrinks:
 * a slim since then makes the old dismissal stale). */
export function nudgeDue(s: Session, dismissed: number | null, open: boolean) {
  return (
    !open &&
    s.cli === 'claude' &&
    s.running &&
    s.kind === 'bg' &&
    s.status === 'idle' &&
    !s.in_flight &&
    !s.pending?.length &&
    !s.outbox?.length &&
    (s.holders || 0) <= 1 &&
    !s.agent_slim &&
    s.window > 0 &&
    s.ctx >= NUDGE_AT * s.window &&
    (dismissed == null || s.ctx < dismissed || s.ctx >= dismissed + 0.05 * s.window)
  )
}

/** R2: at 85% of the window, at an idle moment, one card: the recommended slim preselected and one button. */
export function SlimNudge({ s, blocked }: { s: Session; blocked: boolean }) {
  const open = useStore((st) => st.slim === s.sid || st.setup === s.sid || !!st.distill[s.sid]?.active)
  const [dismissed, dismiss] = useState<number | null>(() => load(nudgeKey(s), null))
  const due = nudgeDue(s, dismissed, open)
  const [est, estimate] = useState<Estimate>()
  const [mode, choose] = useState('')
  const busy = useStore((st) => st.busy['resume:' + s.sid])
  const asked = useRef('')
  useEffect(() => {
    // Estimate afresh each time the card comes up: a card back after "Not now" shows today's numbers.
    if (!due) {
      asked.current = ''
      return
    }
    if (asked.current === s.sid) return
    asked.current = s.sid
    estimate(undefined)
    choose('')
    getSlimEstimate<Estimate>(s.sid, 'auto')
      .then(estimate)
      .catch((e) => estimate({ error: failure(e) }))
  }, [due, s.sid])
  const mail = useMailOption(s.sid, est?.modes?.stripmail)
  const advice = useMemo(() => advise(s, 'card', est, s.last_prompt, true, mail.checked), [est, s, mail.checked])
  useEffect(() => {
    if (advice && !mode) choose(advice.mode)
  }, [advice, mode])
  if (!due) return null
  const options = [
    ['strip', 'Strip'],
    ['trim', 'Trim dialogue'],
    ['sdistill', 'Smart distill'],
    ['offload', 'Strip + offload'],
  ]
  const c = est?.modes?.[mail.mode(mode)]
  const go = () =>
    perform(s.sid, 'resume:' + s.sid, async () => {
      if (mode === 'sdistill') return openDistill(s)
      if (!c || c.error) throw Error('No estimate for this option yet.')
      await slimNow(s, mail.mode(mode), est?.keep ?? 0, c, false)
    })
  const pct = Math.round((s.ctx / s.window) * 100)
  return (
    <div className="card slim-nudge" role="status" aria-label="Slim suggestion">
      <div className="row">
        <h3>{pct}% full: slim now?</h3>
        <button
          data-tip="Hide this until the session grows by another 5% of its window"
          onClick={() => {
            save(nudgeKey(s), s.ctx)
            dismiss(s.ctx)
          }}
        >
          Not now
        </button>
      </div>
      <div className="row">
        {options.map(([m, label]) => (
          <label key={m}>
            <input
              type="radio"
              name={'nudge-' + s.sid}
              value={m}
              checked={mode === m}
              disabled={busy || (m !== 'sdistill' && (!est?.modes?.[mail.mode(m)] || !!est.modes[mail.mode(m)].error))}
              onChange={() => choose(m)}
            />{' '}
            {label}
            {m !== 'sdistill' && est?.modes?.[mail.mode(m)]?.ctx != null && <span className="hint"> → {k(est.modes[mail.mode(m)].ctx)}{m === 'trim' && est.modes.trim.extra ? ', ' + usd(est.modes.trim.extra, s.account || 'a') + ' to read it' : ''}</span>}
          </label>
        ))}
      </div>
      <MailOption option={est?.modes?.stripmail} {...mail} disabled={busy || blocked}
        onChange={(value) => { mail.onChange(value); choose('strip') }} />
      <div className="hint">{est?.error || advice?.reason || 'Estimating…'}</div>
      <div className="row">
        <button className="primary" disabled={busy || blocked || !mode || (mode !== 'sdistill' && !c)} onClick={go}>
          {busy ? 'Working…' : mode === 'sdistill' ? 'Smart distill…' : 'Slim now'}
        </button>
      </div>
    </div>
  )
}
