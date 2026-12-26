import { useEffect, useRef, useState } from 'react'
import { useStore, save, load } from './store'
import { post, notice, follow, perform } from './actions'
import { get } from './stream'
import { k, usd } from './format'
import { Messages } from './Messages'
import { md, renderPromptText } from './text'
import { Dialogs } from './Dialogs'
import type { Row, Session } from './types'
import { distillGoal } from './recommend'
type Epoch = {
  topic: string
  first_id: string
  last_id: string
  first_turn: number
  last_turn: number
  decision: string
  before: number
  after: number
  summary?: string
  outcome?: string
  facts?: string
}
type Plan = { epochs: Epoch[]; context: number; rules: string[] }
type Discussion = { rows: Row[]; plan?: Plan }
type Result = { id: string; fork?: string; notice?: string; separate?: boolean }
export type History = {
  id: string
  start: number
  end: number
  at: number
  outcome: string
  rewound?: boolean
  goal?: string
  context?: number
}
type Live = Discussion & {
  active: true
  id: string
  mode: string
  actor: string
  start: number
  goal: string
  status: string
  phase?: string
  plan_error?: string
  error?: string
  context_error?: boolean
  fresh_cost?: number
  staged?: boolean
  rewind_original: boolean
  recoverable?: boolean
  recovering?: boolean
  revived?: boolean
  locked?: boolean
  saved?: { folder: string; ready: boolean; reason: string } | null
  map_cost?: { over_budget: boolean; estimated_tokens: number; budget_tokens: number }
}
export type Distill = Live | { active: false; result?: Result }
type Quote = {
  active: false
  previous?: boolean
  previous_summary?: string
  recommend: string
  choices: Record<string, { reason: string; cost: number }>
  ctx: number
  window: number
  space: string
  free: number
  used_percent: number
  context_error?: boolean
}
const MODE_LABELS: Record<string, string> = {
  session: 'Discuss here',
  fork: 'Use a copy of this session',
  fresh: 'Start a fresh session that reads the conversation',
}
export function useLive(sid: string) {
  return useStore((st) => {
    const d = st.distill[sid]
    return d?.active ? d : undefined
  })
}
function PlanView({ plan }: { plan?: Plan }) {
  const tokens = (n: number) => (n < 1000 ? n.toLocaleString() : k(n))
  if (!plan) return <div className="hint">The epoch plan will appear here when Claude writes it.</div>
  return (
    <div className="distill-plan" aria-label="Epoch plan">
      <table>
        <caption>Estimated context after Apply · {k(plan.context)}</caption>
        <thead>
          <tr>
            <th>Epoch</th>
            <th>Decision</th>
            <th>Tokens</th>
          </tr>
        </thead>
        <tbody>
          {plan.epochs.map((e) => (
            <tr key={e.first_turn}>
              <td>
                {e.topic}
                <div className="hint">
                  {e.first_id || 'Turn ' + e.first_turn}
                  {e.first_turn === e.last_turn ? '' : '-' + (e.last_id || e.last_turn)}
                </div>
                {(e.summary || e.outcome || e.facts) && (
                  <details>
                    <summary>Details</summary>
                    {[e.outcome, e.facts, e.summary].map((v, i) => v && <p key={i}>{v}</p>)}
                  </details>
                )}
              </td>
              <td>
                <span className={'decision ' + e.decision}>
                  {e.decision[0].toUpperCase() + e.decision.slice(1)}
                </span>
              </td>
              <td>
                {tokens(e.before)} →{' '}
                {e.decision === 'summarize' && !e.summary?.trim() ? 'summary' : tokens(e.after)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {!!plan.rules.length && (
        <details>
          <summary>Saved rules</summary>
          <ul>
            {plan.rules.map((r, i) => (
              <li key={i}>{r}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}
function DiscussionView({ rows, plan }: Discussion) {
  const results = new Map(rows.filter((r) => r.k === 'result').map((r) => [r.id, r.text]))
  return (
    <>
      {rows.map((r, i) => {
        const key = r.pos + ':' + i
        if (r.k === 'step')
          return (
            <div key={key} className="divider">
              - {r.text} -
            </div>
          )
        if (r.k === 'prompt')
          return (
            <div key={key} className="msg prompt">
              <div className="bubble" dangerouslySetInnerHTML={{ __html: renderPromptText(r.text) }} />
            </div>
          )
        if (r.k === 'text')
          return <div key={key} className="msg md" dangerouslySetInnerHTML={{ __html: md(r.text) }} />
        if (r.k === 'error')
          return (
            <div key={key} className="err-row">
              {r.text}
            </div>
          )
        if (r.k === 'tool' || r.k === 'thinking')
          return (
            <details key={key}>
              <summary>{r.k === 'tool' ? r.name + ' ' + (r.summary || '') : 'Thinking'}</summary>
              <pre>{r.text || r.input}</pre>
              {results.get(r.id) && <pre>{results.get(r.id)}</pre>}
            </details>
          )
      })}
      <PlanView plan={plan} />
    </>
  )
}
function InlineDiscussion({
  rows,
  plan,
  sid,
  id,
  busy = false,
}: Discussion & { sid: string; id: string; busy?: boolean }) {
  return (
    <>
      <Messages
        rows={rows}
        query={new URLSearchParams({ sid }).toString()}
        scope={id}
        inserts={[]}
        matched={new Map()}
        pending={false}
        blocked
        busy={busy}
      />
      {plan && <PlanView plan={plan} />}
    </>
  )
}
export function ArchiveDiscussion({ entry, sid }: { entry: History; sid: string }) {
  const [open, toggle] = useState(false),
    [value, set] = useState<Discussion>(),
    [error, fail] = useState(''),
    [pending, busy] = useState(false),
    [revive, setRevive] = useState<{ ready: boolean; reason: string; context?: number }>()
  const active = useStore((st) => !!st.distill[sid]?.active)
  const applying = useStore((st) => st.busy['distill:' + sid])
  // A cancelled distill whose session wrote its plan anyway (e.g. after a manual resend) can still be applied.
  const revivable = (entry.outcome === 'cancelled' || entry.outcome === 'recovered') && !active
  useEffect(() => {
    if (!revivable) return
    let current = true
    get<{ ready: boolean; reason: string; context?: number }>(
      '/api/distill?' + new URLSearchParams({ sid, revive: entry.id }),
    )
      .then((r) => current && setRevive(r))
      .catch(() => current && setRevive(undefined))
    return () => {
      current = false
    }
  }, [sid, entry.id, revivable])
  const applyPlan = () =>
    perform(sid, 'distill:' + sid, async () => {
      await post('distill', { sid, work: entry.id, action: 'revive' })
      const next = await get<Distill>('/api/distill?sid=' + encodeURIComponent(sid))
      useStore.setState((st) => ({ distill: { ...st.distill, [sid]: next } }))
    })
  async function read() {
    if (value || pending) return
    busy(true)
    fail('')
    try {
      set(await get<Discussion>('/api/distill?' + new URLSearchParams({ sid, discussion: entry.id })))
    } catch (e) {
      fail((e as Error).message)
    } finally {
      busy(false)
    }
  }
  return (
    <section className="distill-section" aria-label="Smart distill history">
      <button
        className="distill-history-toggle"
        data-tip={open ? 'Hide the distill discussion' : 'Read the discussion that produced this summary'}
        data-scroll-row={'distill-head:' + entry.id}
        aria-expanded={open}
        onClick={() => {
          toggle(!open)
          if (!open) void read()
        }}
      >
        <strong>Smart distill</strong> · {entry.outcome}{' '}
        {new Date(entry.at * 1000)
          .toLocaleString('en-GB', {
            day: 'numeric',
            month: 'short',
            hour: '2-digit',
            minute: '2-digit',
          })
          .replace(',', '')}
        {entry.context != null ? ' → ' + k(entry.context) : ''}
      </button>
      {revivable && revive?.ready && (
        <button
          className="primary"
          data-tip="The session wrote a plan for this distill after it was cancelled: check it and apply it like a normal Smart distill"
          disabled={applying}
          onClick={applyPlan}
        >
          Apply this plan{revive.context != null ? ' → ' + k(revive.context) : ''}
        </button>
      )}
      {open && (
        <div className="distill-body">
          {entry.goal && <div className="hint">Goal: {entry.goal}</div>}
          {pending && 'Loading discussion…'}
          {error && (
            <div role="alert">
              {error} <button data-tip="Try loading this distill discussion again" onClick={read}>Retry</button>
            </div>
          )}
          {value && <InlineDiscussion {...value} sid={sid} id={entry.id} />}
        </div>
      )}
    </section>
  )
}
function finish(s: Session, r: Result, selected: string) {
  if (r.fork && r.separate) {
    notice(r.fork, r.notice || 'The new session for your task is ready')
    location.hash = encodeURIComponent(r.fork)
  } else if (r.fork) {
    notice(r.fork, r.notice || 'Smart distill fork is ready')
    follow(s, r.fork, selected)
  }
}
export function DistillSetup({ s }: { s: Session }) {
  const { sid } = s
  const [quote, set] = useState<Quote>(),
    [error, fail] = useState(''),
    [fresh, startFresh] = useState(false),
    [mode, pick] = useState(''),
    [retry, refresh] = useState(0)
  const busy = useStore((st) => st.busy['distill:' + sid])
  // The default instruction ends in "Next goal: ": the user types the goal there and presses Enter.
  const [goal, type] = useState(() => load('sess.distill.goal.' + sid, '') || distillGoal())
  const box = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    let current = true
    fail('')
    get<Quote | Live>('/api/distill?' + new URLSearchParams({ sid, quote: '1' }))
      .then((q) => {
        if (!current) return
        if (q.active) useStore.setState((st) => ({ distill: { ...st.distill, [sid]: q }, setup: '' }))
        else {
          set(q)
          pick(q.recommend)
        }
      })
      .catch((e) => {
        if (current) fail(e.message)
      })
    return () => {
      current = false
    }
  }, [sid, retry])
  // Land in the goal box, after the instruction, once it shows (the composer may hold the focus until then).
  const ready = !!quote
  useEffect(() => {
    if (!ready) return
    const frame = requestAnimationFrame(() => {
      const el = box.current
      if (!el) return
      el.focus({ preventScroll: true })
      el.setSelectionRange(el.value.length, el.value.length)
      el.scrollTop = el.scrollHeight
    })
    return () => cancelAnimationFrame(frame)
  }, [ready])
  const begin = () =>
    perform(sid, 'distill:' + sid, async () => {
      if (!quote || !quote.choices[mode]) return
      try {
        await post('distill', {
          sid,
          action: 'start',
          goal,
          fresh,
          mode,
          rewind_original: false,
          cost: quote.choices[mode].cost,
          try_anyway: mode !== 'fresh' && quote.space === 'low',
        })
        save('sess.distill.goal.' + sid, null)
        const live = await get<Distill>('/api/distill?sid=' + encodeURIComponent(sid))
        useStore.setState((st) => ({ distill: { ...st.distill, [sid]: live }, setup: '' }))
      } catch (e) {
        refresh((n) => n + 1)
        throw e
      }
    })
  return (
    <section className="card distill-card" aria-label="Configure Smart distill">
      <h3>Smart distill</h3>
      {error && (
        <div className="err-row">
          {error} <button data-tip="Try calculating the cost and remaining context again" onClick={() => refresh(retry + 1)}>Retry estimate</button>
        </div>
      )}
      {quote ? (
        <>
          <label htmlFor="distill-goal">
            What to keep, and the next goal <span className="hint">(Enter starts, Shift+Enter for a new line)</span>
          </label>
          <textarea
            id="distill-goal"
            ref={box}
            rows={7}
            maxLength={4000}
            placeholder="What should this session work on next?"
            value={goal}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.altKey && !e.metaKey && !e.ctrlKey && !e.nativeEvent.isComposing) {
                e.preventDefault()
                if (quote && !busy) begin()
              }
            }}
            onChange={(e) => {
              type(e.target.value)
              save('sess.distill.goal.' + sid, e.target.value)
            }}
          />
          {quote.previous && (
            <>
              <div className="hint">Previous distill · {quote.previous_summary}</div>
              <div className="row">
                <label>
                  <input
                    type="radio"
                    name="distill-history"
                    checked={!fresh}
                    onChange={() => startFresh(false)}
                  />{' '}
                  Continue
                </label>
                <label>
                  <input
                    type="radio"
                    name="distill-history"
                    checked={fresh}
                    onChange={() => startFresh(true)}
                  />{' '}
                  Start fresh
                </label>
              </div>
            </>
          )}
          <div className="hint">Estimated input cost to start planning</div>
          {Object.entries(quote.choices)
            .sort(([a], [b]) => Number(b === quote.recommend) - Number(a === quote.recommend))
            .map(([id, opt]) => (
              <label key={id} className="distill-choice">
                <input
                  type="radio"
                  name="distill-mode"
                  checked={mode === id}
                  disabled={busy}
                  onChange={() => pick(id)}
                />
                <span>
                  {MODE_LABELS[id]}
                  <br />
                  <span className="hint">{opt.reason}</span>
                </span>
                <span className="hint" data-tip={id === 'fresh' ? 'Estimated cost to read the conversation, including Sonnet helpers when needed' : undefined}>
                  ≈{usd(opt.cost, s.account)}
                </span>
              </label>
            ))}
          <div className={quote.space === 'ok' ? 'hint' : 'notice'}>
            {k(quote.ctx)} / {k(quote.window)} ({quote.used_percent}%) · {k(Math.max(0, quote.free))} free.{' '}
            {quote.context_error
              ? 'The last turn ran out of context.'
              : quote.space === 'low'
              ? 'A discussion here or in a copy may run out of context.'
              : quote.space === 'warn'
                ? 'There is limited room for a discussion here or in a copy.'
                : ''}
          </div>
        </>
      ) : (
        !error && 'Checking context and prices…'
      )}
      <div className="row">
        <button className="primary" data-tip="Start preparing a smaller context using this goal and budget" disabled={!quote || busy} onClick={begin}>
          {busy ? 'Starting…' : mode !== 'fresh' && quote?.space === 'low' ? 'Try anyway' : 'Start'}
        </button>
        <button data-tip="Return to the other options for reducing context" disabled={busy} onClick={() => useStore.setState({ setup: '', slim: sid })}>
          Back to Slim
        </button>
      </div>
    </section>
  )
}
export function DistillLive({ s, live, place }: { s: Session; live: Live; place: 'chat' | 'dock' }) {
  const { sid } = s
  const inline = live.mode === 'session'
  const key = 'distill:' + sid
  const busy = useStore((st) => st.busy[key])
  const dialog = useStore((st) => st.data?.dialogs.some((d) => d.sid === live.actor))
  const rewind = useStore((st) => st.rewinds[live.id] ?? live.rewind_original)
  const storage = 'sess.distill.reply.' + live.id
  const [text, type] = useState(() => load(storage, ''))
  const message = useStore((st) => st.notices[sid])
  // A stopped discussion (its idle session went cold) is woken by Send or Apply on the server.
  const ready = !busy && !live.phase && !live.context_error && !dialog && (live.status === 'idle' || live.status === 'closed')
  // A closed discussion (Recover half done, a revived plan) has no distiller to type to.
  const canSend = ready && !live.staged && !live.locked && !!text.trim()
  const run = (action: string) =>
    perform(sid, key, async () => {
      const selected = useStore.getState().selected
      const current = useStore.getState().distill[sid]
      if (!current?.active || current.id !== live.id) return
      const send = action === 'send'
      const reply = await post<Result>(
        inline && send ? 'send' : 'distill',
        inline && send
          ? { sid, distill: live.id, text: text.trim() }
          : {
              sid,
              work: live.id,
              action,
              ...(send ? { text: text.trim() } : action === 'restart-fresh' ? { cost: live.fresh_cost }
                : inline ? { rewind_original: rewind } : {}),
            },
      )
      if (send) {
        type('')
        save(storage, null)
      }
      if (action === 'restart-fresh' || action === 'recover') {
        const next = await get<Distill>('/api/distill?sid=' + encodeURIComponent(sid))
        useStore.setState((st) => ({ distill: { ...st.distill, [sid]: next } }))
        save(storage, null)
      } else if (reply.fork || action === 'cancel') {
        useStore.setState((st) => ({ distill: { ...st.distill, [sid]: { active: false } } }))
        finish(s, reply, selected)
      }
    })
  const controls = (bottom = false) => (
    <div className={'distill-controls' + (bottom ? ' distill-bottom' : '')}>
      {inline && (
        <label>
          <input
            type="checkbox"
            checked={rewind}
            data-tip="Stop this distill and keep the current conversation"
        disabled={busy || !!live.phase || live.staged}
            onChange={(e) => {
              const checked = e.target.checked
              useStore.setState((st) => ({ rewinds: { ...st.rewinds, [live.id]: checked } }))
            }}
          />{' '}
          Rewind the original afterwards
        </label>
      )}
      <button
        className="primary"
        data-tip="Continue the session with the proposed smaller context"
        disabled={busy || !!live.phase || !live.plan || live.recovering || (!ready && !live.staged && !live.revived)}
        onClick={() => run('apply')}
      >
        Apply
      </button>
      <button
        data-tip="Stop this distill and keep the current conversation"
        disabled={busy || !!live.phase || live.staged || (inline && live.status === 'busy')}
        onClick={() => run('cancel')}
      >
        Cancel
      </button>
      {inline === bottom && live.recoverable && (
        <button
          className="primary"
          data-tip="Strip tool output and thinking from the distiller's conversation and tell it to finish the plan from the summaries it saved on disk. The main session is not changed."
          disabled={busy || !!live.phase}
          onClick={() => run('recover')}
        >
          {live.recovering ? 'Retry Recover' : 'Recover and continue'}
        </button>
      )}
      {inline === bottom && live.saved?.ready && !live.staged && (
        <button
          data-tip={'Build the plan from the summaries saved in ' + live.saved.folder + ' and apply it without the distiller'}
          disabled={busy || !!live.phase || live.status === 'busy'}
          onClick={() => run('apply-saved')}
        >
          Apply from saved summaries
        </button>
      )}
      {inline === bottom && live.context_error && !live.staged && live.mode !== 'fresh' && live.fresh_cost !== undefined && (
        <>
          <button
            data-tip="Keep this goal and read the conversation from disk"
            disabled={busy || !!live.phase}
            onClick={() => run('restart-fresh')}
          >
            Start over with a fresh session
          </button>
          <span className="hint">≈{usd(live.fresh_cost, s.account)}</span>
        </>
      )}
    </div>
  )
  const input = (
    <div className={'composer ' + (inline ? '' : 'distill-reply')}>
      <div className="composer-editor">
        <textarea
          id={inline ? 'input' : 'distill-message'}
          rows={2}
          maxLength={16000}
          aria-label="Message the distiller"
          placeholder={
            inline
              ? 'Reply to the distill… (what to keep, summarize or drop)'
              : 'Refine what to keep or summarize…'
          }
          disabled={live.staged || busy || live.locked}
          value={text}
          onChange={(e) => {
            type(e.target.value)
            save(storage, e.target.value)
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              if (canSend) void run('send')
            }
          }}
        />
      </div>
      <button className="primary" data-tip="Send this feedback to the agent preparing the summary" disabled={!canSend} onClick={() => run('send')}>
        Send
      </button>
    </div>
  )
  if (inline && place === 'dock')
    return (
      <>
        {input}
        {controls(true)}
        {message && <div role="status">{message}</div>}
      </>
    )
  const status =
    live.context_error
      ? 'Claude ran out of context in this discussion.' +
        (live.saved?.ready ? ' Its saved summaries are complete.' : live.recoverable ? ' Recover continues it from its saved summaries.' : '')
      : live.recoverable && !live.phase
      ? 'The distiller is nearly out of context.'
      : live.phase === 'finalizing'
      ? 'Finalizing summaries…'
      : live.phase === 'publishing'
        ? 'Verifying and publishing fork…'
        : busy
          ? 'Working…'
          : live.status === 'busy'
            ? 'Claude is working…'
            : live.status === 'waiting'
              ? 'Waiting for you'
              : live.status === 'closed'
                ? 'Discussion paused: Send or Apply wakes it'
                : ''
  return (
    <section
      className={'distill-section ' + (inline ? 'distill-active' : 'distill-fork')}
      aria-label="Smart distill discussion"
    >
      <header className="distill-head" data-scroll-row={'distill-head:' + live.id}>
        <div className="distill-heading" data-tip={live.goal || undefined}>
          <strong>Smart distill</strong>
          {live.goal && <span className="distill-goal"> · goal: {live.goal}</span>}
          {!inline && (live.mode === 'fresh' ? ' · Fresh session' : ' · Separate fork')}
        </div>
        {controls()}
      </header>
      <div className={'distill-body ' + (inline ? '' : 'distill-chat')} role="log">
        {!inline && dialog && <Dialogs s={{ ...s, sid: live.actor }} />}
        <div className="hint" role="status">
          {status}
        </div>
        {(message || live.error || live.plan_error) && (
          <div className="err-row">{message || live.error || live.plan_error}</div>
        )}
        {live.saved && !live.saved.ready && (live.context_error || live.recoverable) && (
          <div className="hint">Saved summaries are not complete yet: {live.saved.reason}</div>
        )}
        {live.map_cost?.over_budget && (
          <div className="hint">
            Size map · ~{k(live.map_cost.estimated_tokens)} tokens with 40-character previews ·{' '}
            {k(live.map_cost.budget_tokens)} target
          </div>
        )}
        {inline ? (
          <>
            <InlineDiscussion {...live} sid={s.sid} busy={live.status === 'busy'} />
            {!live.plan && <PlanView />}
          </>
        ) : (
          <DiscussionView {...live} />
        )}
      </div>
      {!inline && input}
    </section>
  )
}
export function useDistillResult(s?: Session) {
  const state = useStore((st) => s && st.distill[s.sid])
  const previous = useRef<string>(undefined)
  useEffect(() => {
    if (!s) return
    if (state?.active) {
      previous.current = state.id
      return
    }
    if (state?.result && state.result.id === previous.current)
      finish(s, state.result, useStore.getState().selected)
    previous.current = undefined
  }, [state, s])
}
