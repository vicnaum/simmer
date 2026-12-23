import { Fragment, useState, useEffect, useRef } from 'react'
import { useStore } from './store'
import { ago, now, apiNote, usd, planWeek } from './format'
import { Menu, Chev, href } from './common'
import { get } from './stream'
type Amount = { share: number; amount: number | null }
type Entry = Amount & { sid: string; worker?: boolean; project: string; last_activity: number }
type Project = Amount & { sessions: Entry[]; project: string }
type Report = {
  since: number
  resets: number
  unit: string
  used_pct: number
  amount: number | null
  requests: number
  measured: number
  as_of: number
  cost_usd?: number
  unpriced_requests: number
  unknown_input_requests?: number
  projects: Project[]
  sessions: Entry[]
}
type Response = { report?: Report; pending?: boolean; error?: string }
const dates = new Intl.DateTimeFormat(undefined, {
  weekday: 'short',
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})
const percent = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 }).format
const dollars = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format
const tokens = new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 2 }).format
const date = (n: number) => dates.format(n * 1000)
const expanded = new Map<string, Set<string>>()
export function Weekly({ provider }: { provider: string }) {
  const [{ report, error, pending }, set] = useState<Response>({ pending: true })
  const [retry, refresh] = useState(0)
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => heading.current?.focus({ preventScroll: true }), [])
  useEffect(() => {
    let alive = true,
      timer = 0
    async function poll() {
      const next: Response = await get<Response>('/api/usage-period?provider=' + provider).catch((e) => ({
        error: e.message,
      }))
      if (!alive) return
      set((old) => ({ ...next, report: next.report ?? old.report }))
      timer = window.setTimeout(poll, next.pending ? 1000 : next.error ? 5000 : 30000)
    }
    void poll()
    return () => {
      alive = false
      clearTimeout(timer)
    }
  }, [provider, retry])
  const status = pending ? (
    <p role="status">
      <span className="control-spinner" /> {report ? 'Updating' : 'Loading'} weekly usage…
    </p>
  ) : error ? (
    <p role="alert">
      {error}{' '}
      <button
        data-tip="Try fetching the weekly usage report again"
        onClick={() => {
          set({ report, pending: true })
          refresh(retry + 1)
        }}
      >
        Retry
      </button>
    </p>
  ) : null
  const back = history.state?.usageBack
  return (
    <div className="usage-page">
      <div className="usage-report">
        <nav className="usage-nav">
          <Menu />
          <a href={typeof back === 'string' && back.startsWith('#') ? back : '#'}>← Back</a>
        </nav>
        <h1 ref={heading} tabIndex={-1}>
          {provider === 'claude-b' ? 'Claude B' : provider === 'claude' ? 'Claude' : 'Codex'} weekly usage
        </h1>
        <div id="usage-content">
          {report && report.resets > now() ? (
            <Details report={report} provider={provider} status={status} />
          ) : (
            status || <p className="hint">No current weekly meter reading in the ledger.</p>
          )}
        </div>
      </div>
    </div>
  )
}
export function Details({
  report: r,
  provider,
  status,
}: {
  report: Report
  provider: string
  status: React.ReactNode
}) {
  const [open, toggle] = useState(() => expanded.get(provider) || new Set<string>())
  // The report may arrive before the first list on a direct link.
  useStore((st) => !!st.data)
  const all = Object.values(useStore.getState().data?.sessions || {})
  const known = new Map(all.map((s) => [s.sid, s]))
  for (const row of all) for (const id of row.draft_sources || []) if (!known.has(id)) known.set(id, row)
  const leads = new Set(all.filter((r) => r.role === 'worker').map((r) => r.parent))
  const elapsed = Math.max(0, Math.min(1, (now() - r.since) / (r.resets - r.since)))
  const ratio = r.used_pct / (100 * elapsed),
    isUsd = r.unit === 'usd',
    label = isUsd ? 'Cost' : 'Tokens'
  const account = provider === 'claude-b' ? 'b' : 'a'
  const week = planWeek(account)
  const format = isUsd ? (n: number) => usd(n, account) : tokens
  const amount = (n: number | null) => (n == null ? '-' : format(n))
  const tip = (n: number | null) => (n == null ? undefined : isUsd ? apiNote(n, account) : n.toLocaleString())
  // Below a tenth of the week, whole-percent meter steps make the measured ratio meaningless.
  const subsidy = isUsd && week != null && r.amount && r.used_pct >= 10 ? r.amount / ((r.used_pct / 100) * week) : null
  function rows(items: Entry[], top = false) {
    return (
      <table className="usage-table">
        <thead>
          <tr>
            <th>Session</th>
            <th className="usage-number">{label}</th>
            <th className="usage-number">Share</th>
            <th className="usage-last">Last active</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item, i) => {
            const sid = item.sid && (provider === 'codex' ? 'codex:' : '') + item.sid,
              s = known.get(sid),
              short = item.sid?.slice(0, 8)
            const title = s?.title || (short ? 'Session ' + short : 'Unknown session')
            const last = Math.max(item.last_activity, s?.sid === sid ? s.last_activity || 0 : 0)
            const activity = (
              <time dateTime={new Date(last * 1000).toISOString()} data-tip={date(last)}>
                {ago(last)}
              </time>
            )
            return (
              <tr key={sid || i}>
                <td>
                  <div className="usage-session-title">
                    {sid ? <a href={s ? href(s) : '#' + encodeURIComponent(sid)}>{title}</a> : title}
                  </div>
                  <div className="usage-session-meta">
                    {(s?.agent || s?.agent_was) && <span>{s.agent || s.agent_was}</span>}
                    {s?.role === 'worker' || (!s?.role && item.worker) ? (
                      <span className="usage-worker">Worker</span>
                    ) : s && leads.has(s.key) ? (
                      <span>Lead</span>
                    ) : null}
                    {s?.running && s.sid === sid && (
                      <span>
                        <span className={'dot ' + s.status} />
                        Running
                      </span>
                    )}
                    {s && s.sid !== sid && <span>Earlier transcript {short}</span>}
                    {top && (
                      <span data-tip={item.project || 'Unknown project'}>
                        {item.project || 'Unknown project'}
                      </span>
                    )}
                    <span className="usage-last-small">
                      <span className="sr-only">Last active </span>
                      {activity}
                    </span>
                  </div>
                </td>
                <td className="usage-number" data-tip={tip(item.amount)}>
                  {amount(item.amount)}
                </td>
                <td className="usage-number">{percent(item.share)}</td>
                <td className="usage-last">{activity}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    )
  }
  return (
    <>
      <p className="usage-range">
        {date(r.since)} → {date(r.resets)}
      </p>
      <dl className={'usage-stats' + (isUsd ? ' six' : '')}>
        {[
          ['Weekly allowance used', percent(r.used_pct / 100)],
          ['Week elapsed', percent(elapsed)],
          ['Requests', r.requests.toLocaleString()],
          ...(isUsd && r.amount != null
            ? [
                ...(week == null
                  ? [['At API prices', dollars(r.amount)]]
                  : [
                      ['Subscription used', dollars((r.used_pct / 100) * week) + ' of ' + dollars(week)],
                      ['At API prices', dollars(r.amount)],
                      ['API value per $1 paid', subsidy ? dollars(subsidy) : 'after 10% used'],
                    ]),
              ]
            : [[label, amount(r.amount)]]),
        ].map(([key, v]) => (
          <div key={key}>
            <dt>{key}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
      {(elapsed > 0 || r.used_pct >= 100) && (
        <p className={'usage-pace ' + (r.used_pct >= 100 || ratio > 1.05 ? 'fast' : '')}>
          {r.used_pct >= 100
            ? 'Weekly allowance used up.'
            : ratio > 1.05
              ? ratio.toFixed(1) +
                '× the weekly pace. At this rate, runs out ' +
                date(r.since + (r.resets - r.since) / ratio) +
                '.'
              : ratio < 0.95
                ? 'Under pace.'
                : 'On pace.'}
        </p>
      )}
      <p className="usage-observed">
        Meter sample {date(r.measured)} · Ledger checked {date(r.as_of)}
        {r.cost_usd != null && !isUsd ? ' · ' + dollars(r.cost_usd) + ' for priced requests' : ''}
        {r.unknown_input_requests ? ' · ' + r.unknown_input_requests + ' requests with unknown input (output only)' : ''}
        {isUsd && r.unpriced_requests ? ' · ' + r.unpriced_requests + ' requests without prices' : ''}
      </p>
      {status}
      {r.projects.length ? (
        <>
          <section>
            <div className="usage-section-head">
              <h2>By project</h2>
              <button className="usage-jump" data-tip="Jump to the sessions with the highest usage" onClick={() => document.getElementById('usage-top')?.focus()}>
                Top sessions ↓
              </button>
            </div>
            <table className="usage-table">
              <thead>
                <tr>
                  <th>Project</th>
                  <th className="usage-number">{label}</th>
                  <th className="usage-number">Share</th>
                  <th className="usage-number">≈ of week</th>
                </tr>
              </thead>
              <tbody>
                {r.projects.map((p) => {
                  const visible = open.has(p.project)
                  return (
                    <Fragment key={p.project}>
                      <tr>
                        <td>
                          <button
                            className="usage-project-toggle"
                            data-tip={visible ? 'Hide individual session costs' : 'Show individual session costs'}
                            aria-expanded={visible}
                            onClick={() => {
                              const next = new Set(open)
                              if (visible) next.delete(p.project)
                              else next.add(p.project)
                              toggle(next)
                              expanded.set(provider, next)
                            }}
                          >
                            <Chev open={visible} />
                            {p.project || 'Unknown project'}
                          </button>
                          <span
                            className="usage-project-bar"
                            style={{ width: 'calc((100% - 19px) * ' + p.share + ')' }}
                          />
                        </td>
                        <td className="usage-number" data-tip={tip(p.amount)}>
                          {amount(p.amount)}
                        </td>
                        <td className="usage-number">{percent(p.share)}</td>
                        <td className="usage-number">≈{percent((p.share * r.used_pct) / 100)}</td>
                      </tr>
                      {visible && (
                        <tr>
                          <td className="usage-detail" colSpan={4}>
                            {rows(p.sessions)}
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </section>
          <section>
            <h2 id="usage-top" tabIndex={-1}>
              Top sessions
            </h2>
            {rows(r.sessions, true)}
          </section>
        </>
      ) : (
        <p className="hint">No recorded requests this week.</p>
      )}
    </>
  )
}
