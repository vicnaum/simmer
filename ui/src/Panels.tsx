import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useStore, needs } from './store'
import { notice, perform, post, report } from './actions'
import { get } from './stream'
import { now, usd } from './format'
import { useClock } from './common'
import {
  archive,
  askArchive,
  canOpenTerminal,
  terminal,
  canHold,
  closeSession,
  archiveWorkers,
  panel,
  stick,
  hasMove,
  relocate,
} from './controls'
import { Stick } from './Row'
import { Slim } from './Slim'
import { continueSession, Restart } from './Restart'
import { ForkForTask } from './Fork'
import type { Session } from './types'
export function DockButtons({ s }: { s: Session }) {
  const busy = useStore((st) => st.busy)
  const blocked = useStore((st) => !!st.data && needs(s, st.data))
  const { key } = s
  const move = hasMove(s)
  const lifecycle = busy['archive:' + key] || busy['archive-check:' + key] || busy['life:' + key]
  return (
    <>
      {s.cli === 'claude' && <Stick s={s} />}
      {move && (
        <button
          className="primary"
          data-tip="Continue this conversation in Simmer after leaving the terminal"
          disabled={lifecycle || (s.cli === 'codex' ? blocked : s.status !== 'idle')}
          onClick={() => panel({ kind: 'move', key })}
        >
          Move to background
        </button>
      )}
      {s.cli === 'claude' && (
        <button data-tip="Start a new session for another task, with context from this one" onClick={() => panel({ kind: 'fork', key })}>
          Fork…
        </button>
      )}
      <button
        data-tip={canOpenTerminal(s) ? 'Open this conversation in a separate terminal window' : 'This Claude session has no background job to attach to'}
        disabled={!canOpenTerminal(s) || busy['terminal:' + key]}
        onClick={() => terminal(s)}
      >
        {busy['terminal:' + key] ? 'Opening…' : 'Open in terminal'}
      </button>
      {s.running && (
        <button
          data-tip={move ? 'Move to background before closing from Simmer' : 'Stop the process and keep the conversation available to reopen'}
          disabled={lifecycle || move}
          onClick={() => closeSession(s)}
        >
          Close
        </button>
      )}
      <button
        data-tip={s.state === 'done' ? 'Return this conversation to the project’s regular sessions' : 'File this conversation with the project’s archived sessions'}
        disabled={lifecycle}
        onClick={() => askArchive(s)}
      >
        {s.state === 'done' ? 'Unarchive' : 'Archive'}
      </button>
    </>
  )
}
function Lifecycle({ s, move }: { s: Session; move: boolean }) {
  const [end] = useState(() => now() + 10)
  const time = useClock()
  const key = 'life:' + s.key,
    codex = s.cli === 'codex'
  const blocked = useStore((st) => !!st.data && needs(s, st.data))
  const risk = useStore((st) => st.panel?.risk)
  const busy = useStore((st) => st.busy[key])
  useEffect(() => {
    if (time >= end && !busy) panel()
  }, [time, end, busy])
  const codexActive = codex && (s.status === 'busy' || blocked)
  const allowed = move
    ? hasMove(s) && (codex ? !blocked : s.status === 'idle')
    : s.running && !hasMove(s) && !codexActive
  const message = move
    ? codex
      ? 'Codex will return its terminal to the shell prompt. The conversation, running turn and workers stay in Simmer.'
      : 'Simmer will stop the process in iTerm and resume the same conversation in the background. The iTerm window stays open.'
    : 'Closing ends this session’s process. Its conversation stays here.'
  return (
    <div className="card">
      <h3>{move ? 'Move to background?' : 'Close this session?'}</h3>
      <div className="hint">{message}</div>
      {!move && <div className="hint">{risk}</div>}
      {!move && codexActive && <div className="hint">Resolve the request or stop the turn before closing Codex.</div>}
      <div className="row">
        <button
          className={move ? 'primary' : 'danger'}
          data-tip={move ? 'Continue the same conversation in the background' : 'End this process and keep the conversation'}
          disabled={busy || !allowed || time >= end}
          onClick={() => {
            if (!move) return closeSession(s, true)
            if (now() >= end) return
            if (!codex) {
              panel()
              return continueSession(s, false)
            }
            return perform(s.sid, key, async () => {
              const r = await post('move', { sid: s.sid })
              notice(s.sid, 'Moved to background.')
              report(s.sid, r)
              panel()
            })
          }}
        >
          {busy ? 'Working…' : move ? 'Confirm move' : 'Close session'}
        </button>
        <button data-tip="Close this panel and discard its changes" disabled={busy} onClick={() => panel()}>
          Cancel
        </button>
        <span className="hint">Expires in {Math.ceil(end - time)} s</span>
      </div>
    </div>
  )
}
function Archive({ s }: { s: Session }) {
  const [include, set] = useState(true)
  const busy = useStore((st) => st.busy['archive:' + s.key])
  const sessions = useStore((st) => st.data!.sessions)
  const workers = archiveWorkers(s, sessions)
  const live = workers.filter((w) => w.running).length
  const risk = useStore((st) => st.panel?.risk)
  const idle = !s.running || ['idle', 'shell'].includes(s.status)
  return (
    <div className="card">
      <h3>Archive this session?</h3>
      <div className="hint">
        {s.cli === 'codex'
          ? 'Codex archives the thread too (it unloads from the daemon, and a Codex terminal holding it is quit, resumable later). '
          : s.running
            ? 'It is running ' + (s.kind === 'bg' ? 'in the background' : 'in a terminal window') + '. '
            : ''}
        {!idle && 'It is ' + s.status + ' and can only be stopped when idle. '}Archiving moves it to the
        archived sessions of its project. {risk}
      </div>
      {!!workers.length && (
        <label className="hint" style={{ display: 'flex', gap: 6, alignItems: 'center', marginTop: 6 }}>
          <input type="checkbox" checked={include} disabled={busy} onChange={(e) => set(e.target.checked)} />{' '}
          also archive its {workers.length} worker{workers.length > 1 ? 's' : ''}
          {live ? ' (' + live + ' open. Stopping an idle worker ends its background work.)' : ''}
        </label>
      )}
      <div className="row">
        <button
          className="primary"
          data-tip="Move this conversation into the project’s archived sessions"
          disabled={!idle || busy}
          onClick={() => archive(s, true, true, include ? workers : [])}
        >
          {busy
            ? 'archiving…'
            : s.running
              ? 'Archive and stop' + (include && live ? ' (with workers)' : ' it')
              : 'Archive' + (include && live ? ' and stop idle workers' : '')}
        </button>
        <button data-tip="Close this panel and discard its changes" disabled={busy} onClick={() => panel()}>
          Cancel
        </button>
      </div>
    </div>
  )
}
export function DockPanel({ s, leading = false }: { s: Session; leading?: boolean }) {
  const state = useStore((st) => st.panel)
  if (state?.key !== s.key) return null
  if (leading) return state.kind === 'archive' ? <Archive s={s} /> : null
  if (state.kind === 'move' || state.kind === 'stop')
    return <Lifecycle key={state.kind} s={s} move={state.kind === 'move'} />
  return null
}
function MoveProject({ s, target, busy, standalone }: { s: Session; standalone?: boolean; target?: string; busy: boolean }) {
  const [filter, set] = useState('')
  const [selected, choose] = useState(target || '')
  const [folder, type] = useState('')
  const projects = useStore((st) => st.data!.projects)
  const q = filter.trim().toLowerCase()
  const options = Object.values(projects)
    .filter((p) => p.cwd !== s.cwd && [p.name, p.folder, p.cwd].some((x) => x.toLowerCase().includes(q)))
    .sort((a, b) => b.last - a.last)
  const cwd = folder || selected
  const name = projects[selected]?.name
  const disabled = busy || !cwd.startsWith('/') || cwd === s.cwd
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault()
        if (!disabled) void relocate(s, cwd, standalone)
      }}
    >
      <h2 id="move-project-title">Move to project</h2>
      <p className="small" id="move-project-source">
        {s.title}
      </p>
      {!target && (
        <div id="move-project-choices">
          <label>
            Filter projects{' '}
            <input
              autoFocus
              id="move-project-filter"
              type="search"
              autoComplete="off"
              disabled={busy}
              value={filter}
              onChange={(e) => set(e.target.value)}
            />
          </label>
          <div className="move-project-options" id="move-project-options">
            {options.map((p) => (
              <button
                key={p.cwd}
                data-tip={'Choose ' + p.cwd + ' as the destination folder'}
                type="button"
                disabled={busy}
                aria-pressed={p.cwd === selected}
                onClick={() => {
                  choose(p.cwd)
                  type('')
                }}
              >
                {p.name}
                <span className="small">{p.cwd}</span>
              </button>
            ))}
            {!options.length && <span className="small">No matching projects.</span>}
          </div>
          <label>
            Folder path…{' '}
            <input
              id="move-project-folder"
              type="text"
              disabled={busy}
              autoComplete="off"
              spellCheck={false}
              placeholder="/absolute/folder/path"
              value={folder}
              onChange={(e) => {
                type(e.target.value)
                choose('')
              }}
            />
          </label>
        </div>
      )}
      <p id="move-project-target" aria-live="polite">
        {cwd && 'Destination: ' + (name ? name + ' · ' : '') + cwd}
      </p>
      <div className="row">
        <button type="button" data-tip="Keep this session in its current project" disabled={busy} onClick={() => panel()}>
          Cancel
        </button>
        <button className="primary" data-tip="Move the conversation and its files to the chosen folder" type="submit" autoFocus={!!target} disabled={disabled}>
          {busy ? 'Moving…' : 'Move session'}
        </button>
      </div>
    </form>
  )
}
function Warm({ s, cold, busy }: { s: Session; cold: boolean; busy: boolean }) {
  const [duration, pick] = useState('2'),
    [custom, set] = useState('')
  const time = useClock(),
    price = (s.ctx * (s.cost?.cache_read_per_million || 0)) / 1e6
  const date = new Date(time * 1000)
  date.setDate(date.getDate() + 1)
  date.setHours(+duration, 0, 0, 0)
  const until =
    duration === 'custom' ? Date.parse(custom) / 1000 : duration === '2' ? time + 7200 : date.getTime() / 1000
  const pings = Math.max(0, Math.ceil((until - Math.max(time, (s.req_sent || time) + 2700)) / 2700))
  const hold = (value: number | null) =>
    perform(s.sid, 'hold:' + s.key, async () => {
      await post('keepalive', { sid: s.sid, until: value })
      panel()
    })
  if (cold)
    return (
      <>
        <h2>Wake it to keep warm</h2>
        <p>Send a message to warm the cache. Simmer will then keep this session warm until you unstick it.</p>
        <p>
          About {usd(price * 32, s.account)} per day at this context size. A ping reads the cached context at the
          cache-read price about every 45 minutes. Your first message may cost about {usd(s.cost.turn_cold, s.account)}{' '}
          to wake the cache.
        </p>
        <div className="row">
          <button data-tip="Close this panel and discard its changes" disabled={busy} onClick={() => panel()}>
            Cancel
          </button>
          <button className="primary" data-tip="Start keeping the context warm after your next message" disabled={busy} onClick={() => stick(s, 'when_warm')}>
            {busy ? 'Sticking…' : 'Wake it to keep warm'}
          </button>
        </div>
      </>
    )
  return (
    <>
      <h2>Keep warm until…</h2>
      <p>{s.title}</p>
      {s.hold_until > time && (
        <p>
          Current hold · warm until{' '}
          {new Date(s.hold_until * 1000).toLocaleTimeString([], {
            hour: '2-digit',
            minute: '2-digit',
            hourCycle: 'h23',
          })}
        </p>
      )}
      <label>
        Duration{' '}
        <select value={duration} onChange={(e) => pick(e.target.value)}>
          <option value="2">2 hours</option>
          <option value="9">Tomorrow at 09:00</option>
          <option value="11">Tomorrow at 11:00</option>
          <option value="custom">Custom</option>
        </select>
      </label>
      {duration === 'custom' && (
        <label>
          Until
          <input type="datetime-local" value={custom} onChange={(e) => set(e.target.value)} />
        </label>
      )}
      <p className="small">
        {!canHold(s)
          ? 'The session needs a warm cache to set a hold.'
          : !(until > time)
            ? 'Choose a future time.'
            : '≈' +
              usd(price * pings, s.account) +
              ' for ' +
              pings +
              (pings === 1 ? ' ping at ' : ' pings at ') +
              usd(price, s.account) +
              ' each · ≈' +
              usd(s.cost.turn_cold, s.account) +
              ' for one cold wake. Pings are about 45 minutes apart while eligible.'}
      </p>
      <div className="row">
        <button data-tip="Close this panel and discard its changes" disabled={busy} onClick={() => panel()}>
          Cancel
        </button>
        {s.hold_until > time && (
          <button data-tip="Let the context cache expire on its normal schedule" disabled={busy} onClick={() => hold(null)}>
            Release hold
          </button>
        )}
        <button
          className="primary"
          data-tip="Keep the context cached until the selected time"
          disabled={busy || !canHold(s) || !(until > time)}
          onClick={() => hold(until)}
        >
          {busy ? 'Saving…' : 'Set hold'}
        </button>
      </div>
    </>
  )
}
export function Modal() {
  const state = useStore((st) => st.panel)
  const s = useStore((st) => state && st.data?.sessions[state.key])
  const busy = useStore((st) => !!state && !!st.busy[state.kind + ':' + state.key])
  const msg = useStore((st) => s && st.notices[s.sid])
  const trust = useStore((st) => s && st.trust[s.sid])
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    if (ref.current && !ref.current.open) ref.current.showModal()
  }, [state, s])
  if (!s || !state || ['archive', 'move', 'stop'].includes(state.kind)) return null
  return (
    <dialog
      ref={ref}
      id={state.kind}
      aria-labelledby={state.kind === 'continue-account' ? 'continue-title' : state.kind === 'restart' ? 'restart-title' : state.kind === 'move-project' ? 'move-project-title' : state.kind === 'fork' ? 'fork-title' : undefined}
      className={'keep-warm-dialog ' + (state.kind === 'move-project' ? 'move-project-dialog' : state.kind === 'fork' || state.kind === 'continue-account' ? 'fork-wide' : '')}
      onCancel={(e) => (busy ? e.preventDefault() : panel())}
    >
      {state.kind === 'continue-account' ? (
        state.target !== s.sid || state.account !== (s.account || 'a') || !state.destination ? (
          <button disabled={busy} onClick={() => panel()}>{busy ? 'Continuing…' : 'Session changed. Close'}</button>
        ) : (
          <Slim key={s.sid} s={s} destination={state.destination} blocked={busy}
            close={() => { if (useStore.getState().panel === state) panel() }} />
        )
      ) : state.kind === 'restart' ? (
        <Restart key={state.target} repair={state.repair} s={s} busy={busy} />
      ) : state.kind === 'notes' ? (
        <>
          <pre>{state.target}</pre>
          <button data-tip="Return to the conversation (Esc)" onClick={() => panel()}>Close</button>
        </>
      ) : state.kind === 'fork' ? (
        <ForkForTask s={s} />
      ) : state.kind === 'move-project' ? (
        <MoveProject standalone={state.detach} s={s} target={state.target} busy={busy} />
      ) : (
        <Warm s={s} cold={state.kind === 'stick'} busy={busy} />
      )}
      {msg && <p role="alert">{msg}</p>}
      {trust && state.kind !== 'continue-account' && (
        <button
          data-tip="Approve access to this workspace for Claude"
          onClick={() =>
            perform(s.sid, 'trust:' + s.sid, async () => report(s.sid, await post('trust-workspace', trust)))
          }
        >
          Trust workspace {trust.cwd}
        </button>
      )}
    </dialog>
  )
}
