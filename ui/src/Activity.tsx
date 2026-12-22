import { useState } from 'react'
import { failure, notice, post } from './actions'
import { Elapsed } from './common'
import { fmtTime } from './format'
import type { Activity, Agent, Todo, Workflow } from './types'

export type Child = { id: string; workflow?: string; label: string; type: string }
type Open = (child: Child) => void
function Tokens({ n = 0 }: { n: number }) {
  return (
    <span className="running-tokens">
      ↓ {n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1000 ? (n / 1000).toFixed(1) + 'k' : n} tokens
    </span>
  )
}
const spinner = <span className="activity-spinner" aria-hidden="true" />
function Flow({ w, open }: { w: Workflow; open: Open }) {
  const [expanded, toggle] = useState(false),
    id = 'workflow-agents-' + w.id
  const phases = w.phases.map((p) => (p.name || 'Unassigned') + ' ' + p.finished + '/' + p.total).join(' · ')
  return (
    <div className="running-workflow" data-worker-row={w.id}>
      <div className="running-row">
        <span className="run-ind">{spinner}</span>
        <button
          className="running-label run-link"
          aria-expanded={expanded}
          aria-controls={id}
          data-tip={expanded ? 'Hide agents in this workflow' : 'Show agents in this workflow'}
          onClick={() => toggle(!expanded)}
        >
          {expanded ? '▾' : '▸'} {w.name}
        </button>
        <Elapsed {...w} />
        <Tokens n={w.tokens} />
      </div>
      <div className="workflow-progress">
        <progress value={w.finished} max={w.total || 1} aria-label={w.name + ' agents finished'} />
        <span>
          {w.finished}/{w.total} agents
        </span>
      </div>
      {phases && <div className="workflow-phases">{phases}</div>}
      <div id={id} className={expanded ? 'workflow-agents' : ''} hidden={!expanded}>
        {expanded &&
          w.agents.map((a) => (
            <div className="running-row" key={a.id}>
              <button
                className="running-label run-link"
                data-agent={a.id}
                data-tip={'Read the conversation for ' + a.label}
                onClick={() =>
                  open({
                    id: a.id,
                    workflow: w.id,
                    label: a.label,
                    type: ['Workflow', a.phase].filter(Boolean).join(' · '),
                  })
                }
              >
                {a.label}
              </button>
              <Tokens n={a.tokens} />
              <span className="running-action">
                {a.phase ? a.phase + ' · ' : ''}
                {a.finished ? 'Finished' : 'Working'}
              </span>
            </div>
          ))}
      </div>
    </div>
  )
}
function StopTask({ sid, task, tip }: { sid: string; task: object; tip: string }) {
  const [state, set] = useState<string>()
  const sent = state === 'stopping' || state === 'stopped'
  return (
    <button
      className="agent-stop"
      disabled={sent}
      data-tip={state && !sent ? state : tip}
      onClick={async () => {
        set('stopping')
        try {
          const r = await post<{ warning?: string }>('stop-agent', { sid, ...task })
          if (r.warning) notice(sid, r.warning)
          set('stopped')
        } catch (e) {
          set(failure(e))
          notice(sid, failure(e))
        }
      }}
    >
      {state === 'stopping' ? 'Stopping…' : state === 'stopped' ? 'Stopped' : 'Stop'}
    </button>
  )
}
function Worker({ a, open, sid }: { a: Agent; open: Open; sid?: string }) {
  const label = [a.type, a.description].filter(Boolean).join(' · ')
  const title = [label, a.model, a.updated ? 'Last active ' + fmtTime(a.updated * 1000) : '']
    .filter(Boolean)
    .join(' · ')
  const state = a.waiting
    ? 'waiting on ' + a.waiting + ' shell' + (a.waiting === 1 ? '' : 's')
    : a.action || (a.finished ? 'Finished' : 'Working')
  return (
    <div className={'running-row' + (a.error ? ' agent-error' : '')} data-worker-row={a.id}>
      <span className="run-ind">{!a.finished && spinner}</span>
      <button
        className="running-label run-link"
        data-agent={a.id}
        data-tip={'Read this subagent’s conversation. ' + title}
        onClick={() => open({ id: a.id, label: a.label || a.description || a.type, type: a.type })}
      >
        {label}
      </button>
      <span className={'running-action' + (a.waiting ? ' waiting' : '')} data-tip={state}>
        {state}
      </span>
      <Elapsed {...a} />
      <Tokens n={a.tokens} />
      {sid && !a.finished && a.started && (
        <StopTask sid={sid} task={{ id: a.id, type: a.type, started: a.started }} tip="Stop this subagent. The rest of the session keeps running." />
      )}
    </div>
  )
}
/** Claude's own task list (TaskCreate), shown like the terminal: current in bold, open ones, done folded. */
export function Todos({ todos }: { todos: Todo[] }) {
  const [showDone, setShowDone] = useState(false)
  const open = todos.filter((t) => t.status !== 'completed'),
    done = todos.filter((t) => t.status === 'completed')
  if (!open.length) return null
  return (
    <div className="todo-list">
      {[...open, ...(showDone ? done : [])].map((t, i) => (
        <div key={t.id || i} className={'todo-row ' + (t.status || 'pending')}>
          <span className="todo-box" aria-hidden="true">
            {t.status === 'in_progress' ? '■' : t.status === 'completed' ? '✓' : '□'}
          </span>
          <span className="todo-text">{t.subject}</span>
        </div>
      ))}
      {done.length > 0 && (
        <button type="button" className="todo-more" aria-expanded={showDone} onClick={() => setShowDone(!showDone)}>
          {showDone ? 'Hide done' : '+' + done.length + ' done'}
        </button>
      )}
    </div>
  )
}

export function Running({
  a = {},
  status,
  dialog,
  open,
  sid,
  mod,
}: {
  sid?: string
  mod?: boolean
  a?: Activity
  status: string
  dialog: boolean
  open: Open
}) {
  const [show, setShow] = useState(false)
  status = a.status || status
  const { agents = [], tasks = [], workflows = [], background_tasks: bg = 0 } = a
  const active = agents.filter((t) => !t.finished),
    finished = agents.filter((t) => t.finished)
  const working = !dialog && (a.in_flight || (status === 'busy' && !a.turn_ended))
  const simple = !working && !agents.length && !tasks.length && !bg && !workflows.length
  const state =
    dialog || status === 'waiting'
      ? simple
        ? 'Waiting for you'
        : 'Waiting for a dialog'
      : status === 'closed'
        ? 'Stopped'
        : a.in_flight || (working && !active.length && !tasks.length && !workflows.length)
          ? 'Working'
          : active.length
            ? 'Waiting for ' + active.length + ' subagent' + (active.length === 1 ? '' : 's')
            : bg
              ? 'Waiting'
              : tasks.length
                ? 'Waiting for a wakeup'
                : 'Idle'
  return (
    <div className="conversation-activity" id="running-now">
      <div className="running-head">
        {working ? (
          <>
            <strong>
              {spinner}
              {(a.todos || []).find((t) => t.status === 'in_progress')?.activeForm
                ? (a.todos || []).find((t) => t.status === 'in_progress')!.activeForm + '…'
                : 'Claude is working…'}
            </strong>
            <Elapsed started={a.turn} />
            <span role="status">{state}</span>
          </>
        ) : (
          <strong role="status">{state}</strong>
        )}
        {bg > 0 && (
          <span>
            {bg} background task{bg === 1 ? '' : 's'}
          </span>
        )}
        {finished.length > 0 && (
          <button data-tip={show ? 'Hide finished subagents' : 'Show finished subagents and their conversations'} aria-expanded={show} aria-controls="running-list" onClick={() => setShow(!show)}>
            {finished.length} finished
          </button>
        )}
      </div>
      {a.todos && a.todos.length > 0 && <Todos todos={a.todos} />}
      {!simple && (
        <div className="running-list" id="running-list">
          {workflows.map((w) => (
            <Flow w={w} key={w.id} open={open} />
          ))}
          {[...active, ...(show ? finished : [])].map((a) => (
            <Worker key={a.id} a={a} open={open} sid={sid} />
          ))}
          {tasks.map((t, i) => (
            <div className="running-row" key={t.id || i}>
              <span className="run-ind">{t.due ? '◷' : spinner}</span>
              <span className="running-label" data-tip={t.due ? 'Wakes ' + fmtTime(t.due * 1000) : t.name}>
                {t.due ? 'Wakeup · ' : ''}
                {t.name}
              </span>
              <span className="running-action" />
              <Elapsed {...t} />
              {sid && mod && t.id && !t.due && (
                <StopTask sid={sid} task={{ id: t.id }} tip="Stop this background command. The rest of the session keeps running." />
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
