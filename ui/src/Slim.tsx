import { useEffect, useState } from 'react'
import { useStore } from './store'
import { get } from './stream'
import { post, report, perform, follow } from './actions'
import { drain, change, type Item } from './delivery'
import { leftoverWork } from './controls'
import { k, usd, subPrices } from './format'
import type { Session } from './types'
const modes = [
  ['asis', 'As is', 're-read everything'],
  ['strip', 'Strip', 'drop tool output and thinking, every word of the dialogue stays'],
  [
    'offload',
    'Strip + offload history',
    'older turns move to files with a pointer, the last N prompts stay word for word',
  ],
  ['distill', 'Summarize older part', 'like offload, plus a Haiku-written handoff note of the older part'],
  ['smart', 'Shorten tool results', 'Haiku summarizes large inline text tool results and saves each full result to a file'],
]
type Choice = { ctx: number; cost: number; extra?: number; error?: string; results?: number }
type Estimate = { modes?: Record<string, Choice>; prompts?: number; error?: string }
export function Slim({
  s,
  item,
  close,
  blocked,
}: {
  s: Session
  item?: Item
  close: () => void
  blocked: boolean
}) {
  const { sid } = s
  const [mode, pick] = useState('asis'),
    [value, set] = useState('10'),
    [keep, commit] = useState(10),
    [est, estimate] = useState<Estimate>()
  const busy = useStore((st) => st.busy['resume:' + sid])
  useEffect(() => {
    const timer = setTimeout(() => commit(Math.max(1, Math.min(200, parseInt(value) || 10))), 400)
    return () => clearTimeout(timer)
  }, [value])
  useEffect(() => {
    let live = true
    estimate(undefined)
    get<Estimate>('/api/slim-estimate?' + new URLSearchParams({ sid, keep: String(keep) }))
      .then((e) => {
        if (live) estimate(e)
      })
      .catch((e) => {
        if (live) estimate({ error: e.message })
      })
    return () => {
      live = false
    }
  }, [sid, keep])
  const quote = item?.quote
  const leftover = !item && leftoverWork(s)
  const restriction =
    quote && !quote.can_slim
      ? 'Slim is unavailable for this message.'
      : s.running &&
          !leftover &&
          (s.status !== 'idle' || (s.holders || 0) > 1 || s.pending?.length || s.in_flight)
        ? 'Wait until the session is idle to slim it.'
        : ''
  const choice = (m: string): Choice | undefined =>
    m === 'asis' && quote
      ? { ctx: quote.ctx ?? s.ctx, cost: quote.cost! }
      : (est?.modes?.[m] ?? (m === 'asis' ? { ctx: s.ctx, cost: s.cost.turn_cold } : undefined))
  const unavailable = (m: string) =>
    m !== 'asis' && (restriction || choice(m)?.error || (m === 'smart' && choice(m)?.results === 0))
  const go = () =>
    perform(sid, 'resume:' + sid, async () => {
      if (item) {
        await drain(s, mode, keep)
        return
      }
      if (s.running && mode === 'asis') {
        close()
        return
      }
      const selected = useStore.getState().selected,
        c = choice(mode)!
      const r = await post(s.running ? 'slim' : 'resume', {
        sid,
        slim: mode,
        keep,
        ...(leftover ? { stop_work: true } : {}),
        cold_quote: { ctx: c.ctx, cost: c.cost },
      })
      report(sid, r)
      if (r.fork) follow(s, r.fork, selected)
      close()
    })
  return (
    <div className="card slim" style={{ background: 'var(--panel)' }}>
      <h3>Cold-cache options</h3>
      <div className="hint">
        {s.running ? 'Slim stops the idle session and opens a smaller fork in the background. ' : ''}Estimates
        show context and cold-cache cost for the next turn.{' '}
        {est?.prompts && est.prompts + ' prompts in this session.'}
      </div>
      {item?.error && <div className="hint">{subPrices(item.error)}.</div>}
      {restriction && <div className="hint">{restriction}</div>}
      {leftover && (
        <div className="leftover" role="note">
          <b>Background work is still running{s.pending?.length ? ': ' + s.pending.join(', ') : ''}.</b> Slimming stops it.
        </div>
      )}
      {est?.error && <div className="err-row">{est.error}</div>}
      <div className="slimrows">
        {modes.map(([m, label, what]) => {
          const c = choice(m)
          return (
            <label key={m} className={'slimrow ' + (mode === m ? 'on' : '')}>
              <input
                type="radio"
                name="slim"
                disabled={busy || !!unavailable(m)}
                checked={mode === m}
                onChange={() => pick(m)}
              />
              <span className="sl">
                {label}
                <br />
                <span className="hint">
                  {c?.error ||
                    (m === 'smart' && c?.results === 0
                      ? 'No large text tool results'
                      : m === 'smart' && c?.results
                        ? what + ' (' + c.results + ' results)'
                        : what)}
                </span>
              </span>
              <span className="sp">
                {c && !c.error && Number.isFinite(c.cost)
                  ? k(c.ctx ?? s.ctx) +
                    ' · ≈' +
                    usd(c.cost) +
                    (c.extra ? ' + ' + usd(c.extra) + ' Haiku' : c.results ? ' + <0.1¢ Haiku' : '')
                  : est
                    ? '-'
                    : '…'}
              </span>
            </label>
          )
        })}
      </div>
      <div className="row">
        <button
          className="primary"
          data-tip={item ? 'Send your queued draft using the selected option' : 'Reopen this conversation using the selected option'}
          disabled={
            busy || item?.editing || blocked || !!unavailable(mode) || !choice(mode) || Number(value) !== keep
          }
          onClick={go}
        >
          {busy ? 'Working…' : item ? 'Send' : leftover && mode !== 'asis' ? 'Stop it and slim' : 'Resume'}
        </button>
        {!item && (
          <button
            data-tip="Open the setup for an agent-assisted context summary"
            disabled={busy || blocked || !!restriction || leftover}
            onClick={() => useStore.setState({ setup: sid, slim: '' })}
          >
            Smart distill…
          </button>
        )}
        <button data-tip={item ? 'Cancel delivery of this queued message' : 'Return to the session before making a change'} disabled={busy} onClick={() => (item ? change(s, item, 'cancel') : close())}>
          Cancel
        </button>
        <label className="hint">
          Keep the last{' '}
          <input
            id="slim-keep"
            type="text"
            autoComplete="off"
            disabled={busy}
            style={{ width: 56 }}
            inputMode="numeric"
            value={value}
            onChange={(e) => set(e.target.value)}
            onBlur={() => set(String(Math.max(1, Math.min(200, parseInt(value) || 10))))}
          />{' '}
          prompts word for word
        </label>
      </div>
      {!item && <div className="hint">Go through the conversation with Claude and decide what to keep, summarize or drop</div>}
    </div>
  )
}
