import { StripOptions, useStripOptions, type Groups } from './StripOptions'
import { Fragment, useEffect, useState } from 'react'
import { useStore } from './store'
import { KEEP } from './recommend'
import { failure, post } from './actions'
import { panel } from './controls'
import { get, getSlimEstimate } from './stream'
import { k, usd } from './format'
import type { Session } from './types'

type Estimate = {
  groups?: Groups
  ctx: number
  modes?: Record<string, { mail?: number; count?: number; ctx: number; cost: number; error?: string }>
  error?: string
}
const kinds = [
  ['asis', 'Everything', 'an exact copy of the conversation'],
  ['strip', 'Strip', 'without old tool output and thinking, every word of the conversation stays'],
  ['offload', 'Recent only', 'the last messages word for word, older ones saved to files it can read'],
  ['smart', 'Smart, for this task', 'Claude reads the conversation first and keeps what matters for the task'],
] as const

/** A new session for another task, with context from this one. The original is not touched. */
export function ForkForTask({ s }: { s: Session }) {
  const projects = useStore((st) => st.data?.order)
  const [task, describe] = useState(''),
    [name, call] = useState(''),
    [cwd, place] = useState(s.cwd),
    [mode, pick] = useState<string>('strip'),
    [start, setStart] = useState(true),
    [estimate, set] = useState<Estimate>(),
    [smart, price] = useState<number>(),
    [error, fail] = useState(''),
    [busy, work] = useState(false)
  useEffect(() => {
    getSlimEstimate<Estimate>(s.sid, KEEP)
      .then(set)
      .catch((e) => set({ ctx: s.ctx, error: e.message }))
    get<{ choices?: Record<string, { cost: number }> }>(
      '/api/distill?' + new URLSearchParams({ sid: s.sid, quote: '1' }),
    )
      .then((q) => price(q.choices?.fresh?.cost))
      .catch(() => price(undefined))
  }, [s.sid, s.ctx])
  const strip = useStripOptions(s.sid, estimate)
  const size = (m: string) =>
    m === 'asis'
      ? k(estimate?.ctx ?? s.ctx)
      : m === 'smart'
        ? smart == null
          ? 'needs an idle session'
          : smart < 0.001
            ? 'reading < 0.1¢'
            : 'reading ≈' + usd(smart, s.account)
        : strip.modes?.[m]
          ? k(strip.modes[m].ctx)
          : estimate
            ? '-'
            : 'Estimating…'
  const ready = !!task.trim() && !!cwd.trim() && !busy && (mode !== 'smart' || smart != null)
  async function submit() {
    work(true)
    fail('')
    try {
      const r = await post<{ fork?: string }>('fork', {
        sid: s.sid,
        mode: strip.mode(mode),
        task,
        name: name.trim(),
        cwd: cwd.trim(),
        start,
        keep: KEEP,
        ...(mode === 'smart' ? { cost: smart } : {}),
      })
      panel()
      if (r.fork) location.hash = encodeURIComponent(r.fork)
    } catch (e) {
      fail(failure(e))
    } finally {
      work(false)
    }
  }
  return (
    <form
      className="fork-dialog"
      onSubmit={(e) => {
        e.preventDefault()
        if (ready) void submit()
      }}
    >
      <h2 id="fork-title">Fork for a task</h2>
      <p className="small">
        A new session{(s.account || 'a') !== 'a' ? ' on Claude ' + s.account!.toUpperCase() : ''} with context from <b>{s.title}</b>. That one stays as it is and can keep running.
      </p>
      <label>
        Task
        <textarea
          autoFocus
          rows={3}
          value={task}
          disabled={busy}
          placeholder="What should the new session do?"
          onChange={(e) => describe(e.target.value)}
        />
      </label>
      <div className="fork-row">
        <label>
          Name <span className="small">(optional)</span>
          <input
            type="text"
            value={name}
            disabled={busy}
            placeholder={task.split('\n')[0].slice(0, 60)}
            onChange={(e) => call(e.target.value)}
          />
        </label>
        <label>
          Folder
          <input
            type="text"
            list="fork-folders"
            value={cwd}
            disabled={busy}
            spellCheck={false}
            onChange={(e) => place(e.target.value)}
          />
          <datalist id="fork-folders">
            {projects?.map((p) => (
              <option key={p} value={p} />
            ))}
          </datalist>
        </label>
      </div>
      <fieldset className="fork-kinds" disabled={busy}>
        <legend>What it takes along</legend>
        {kinds.map(([value, label, what]) => (
          <Fragment key={value}>
            <label className={'slimrow ' + (mode === value ? 'on' : '')}>
              <input type="radio" name="fork-kind" checked={mode === value} onChange={() => pick(value)} />
              <span className="sl">
                {label}
                <br />
                <span className="hint">{value === 'strip' && strip.groups ? 'your messages and the agent\'s text, without tool output and thinking' : what}</span>
              </span>
              <span className="sp">{size(strip.mode(value))}</span>
            </label>
            {value === 'strip' && <StripOptions {...strip} disabled={busy} onPick={() => pick('strip')} />}
          </Fragment>
        ))}
      </fieldset>
      {mode === 'smart' && (
        <p className="small">
          Claude reads the conversation in a separate session and shows you what it would keep. You check it, then Apply
          makes the new session.
        </p>
      )}
      <label className="fork-start">
        <input type="checkbox" checked={start} disabled={busy} onChange={(e) => setStart(e.target.checked)} /> Start
        working on the task right away
      </label>
      {error && <p className="new-error">{error}</p>}
      <div className="row">
        <button type="button" data-tip="Close without making a new session" disabled={busy} onClick={() => panel()}>
          Cancel
        </button>
        <button className="primary" data-tip="Make the new session in the background" disabled={!ready}>
          {busy ? (mode === 'smart' ? 'Starting…' : 'Forking…') : mode === 'smart' ? 'Read and propose' : 'Fork'}
        </button>
      </div>
    </form>
  )
}
