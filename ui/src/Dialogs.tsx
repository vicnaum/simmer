import { useState, useRef, useEffect } from 'react'
import { useStore } from './store'
import { post, perform, failure } from './actions'
import { get } from './stream'
import { interrupt } from './Edit'
import { md } from './text'
import type { Field, Dialog, Question, Session } from './types'
type Answer = (action: string, extra?: object) => void

export function answerText(q: Question, picks: string[], free: string) {
  return q.multiSelect ? [...picks, free.trim()].filter(Boolean).join(', ') : free.trim() || picks[0] || ''
}
/** Esc closes an open question, as in the terminal. Not while typing in a field of its own, nor with a menu open. */
function useEscape(close: () => void, enabled = true) {
  const latest = useRef(close)
  latest.current = close
  useEffect(() => {
    if (!enabled) return
    const escape = (event: KeyboardEvent) => {
      if (
        event.key !== 'Escape' ||
        event.repeat ||
        event.isComposing ||
        document.querySelector('dialog[open],#lightbox,#ctxmenu,#rename-input') ||
        (event.target as Element)?.matches?.('input,textarea:not(#input),select')
      )
        return
      event.preventDefault() // before the message box takes it as "stop the turn"
      latest.current()
    }
    document.addEventListener('keydown', escape, true)
    return () => document.removeEventListener('keydown', escape, true)
  }, [enabled])
}
function Questions({ d, answer }: { d: Dialog; answer: Answer }) {
  const codex = d.tool === 'codex:question'
  const [picks, set] = useState<Record<number, string[]>>({}),
    [other, type] = useState<Record<number, string>>({})
  const questions = d.input.questions || []
  const answers = Object.fromEntries(
    questions.map((q, i) => [codex ? q.id : q.question, answerText(q, picks[i] || [], other[i] || '')]),
  )
  const decline = () => answer('deny', { message: 'The user declined to answer.' })
  useEscape(decline, !codex && !Object.values(picks).some((v) => v.length) && !Object.values(other).some(Boolean)) // never what was chosen
  const disabled = codex && (!questions.length || Object.values(answers).some((v) => !v))
  return (
    <>
      <h3>{codex ? 'Codex' : 'Claude'} is asking</h3>
      {questions.map((q, i) => {
        const values = picks[i] || []
        return (
          <div key={i} className="q">
            <div className="qh">
              {q.header}
              {q.multiSelect ? ' · pick any' : ''}
            </div>
            <div>{q.question}</div>
            <div className="opts">
              {q.options?.map((o) => {
                const on = values.includes(o.label)
                return (
                  <button
                    key={o.label}
                    data-tip={o.description || (on ? 'Deselect this option' : 'Choose this option')}
                    className={on ? 'on' : ''}
                    aria-pressed={on}
                    onClick={() =>
                      set({
                        ...picks,
                        [i]: q.multiSelect
                          ? on
                            ? values.filter((v) => v !== o.label)
                            : [...values, o.label]
                          : [o.label],
                      })
                    }
                  >
                    {o.label}
                  </button>
                )
              })}
            </div>
            {(!codex || q.isOther || !q.options?.length) && (
              <input
                type="text"
                placeholder={codex ? 'your answer' : '…or type your own answer'}
                value={other[i] || ''}
                onChange={(e) => type({ ...other, [i]: e.target.value })}
              />
            )}
          </div>
        )
      })}
      <div className="row">
        <button className="primary" data-tip="Send these choices and let the conversation continue" disabled={disabled} onClick={() => answer('allow', { answers })}>
          Send answers
        </button>
        {!codex && (
          <>
            <button data-tip="Close it without answers (Esc). Claude goes on" onClick={decline}>Decline</button>
            <span className="hint">also shown in the session's terminal - the first answer wins</span>
          </>
        )}
      </div>
    </>
  )
}
export function validation(f: Field, v: unknown) {
  if (Array.isArray(v) && (v.length < (f.minItems ?? 0) || v.length > (f.maxItems ?? Infinity)))
    return (
      'Select at least ' +
      (f.minItems ?? 0) +
      (f.maxItems == null ? '' : ' and at most ' + f.maxItems) +
      ' options.'
    )
  if (typeof v === 'string') {
    const length = Array.from(v).length
    if (length < (f.minLength ?? 0)) return 'Enter at least ' + f.minLength + ' characters.'
    if (length > (f.maxLength ?? Infinity)) return 'Enter at most ' + f.maxLength + ' characters.'
    if (
      f.format === 'date-time' &&
      (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/i.test(v) ||
        !Number.isFinite(Date.parse(v)))
    )
      return 'Enter a date and time with a time zone.'
  }
  if (v !== undefined && f.type === 'integer' && !Number.isInteger(v)) return 'Enter a whole number.'
  return ''
}
function Elicitation({ d, answer, s }: { d: Dialog; answer: Answer; s: Session }) {
  const inp = d.input,
    codex = d.mode === 'codex'
  const touched = useRef(new Set<number>())
  const terminal = codex ? 'codex resume ' + s.sid.slice(6) : (s.account || 'a') !== 'a' ? 'Open in terminal' : 'claude attach ' + (s.job || '')
  const heading = (
    <>
      <h3>{inp.server || 'MCP server'}</h3>
      <div className="elicitation-message">{inp.message}</div>
    </>
  )
  const decline = (
    <button type="button" data-tip="Tell the agent you declined this request" onClick={() => answer('decline')}>
      Decline
    </button>
  )
  const rest = (
    <>
      {decline}
      <button type="button" data-tip="End this request without sending the form" onClick={() => answer('cancel')}>
        Cancel
      </button>
      {!codex && (
        <button type="button" data-tip="Leave the request for you to handle in the terminal" onClick={() => answer('defer')}>
          Answer in terminal
        </button>
      )}
    </>
  )
  if (inp.mode === 'url') {
    let link = ''
    try {
      const u = new URL(inp.url || '')
      if (['http:', 'https:'].includes(u.protocol)) link = u.href
    } catch {}
    return (
      <>
        {heading}
        {link && (
          <a className="elicitation-link" href={link} target="_blank" rel="noopener noreferrer">
            {link}
          </a>
        )}
        <div className="row">
          {(!codex || link) && (
            <button className="primary" data-tip="Continue after completing the linked step" onClick={() => answer(codex ? 'accept' : 'defer')}>
              Done
            </button>
          )}
          {decline}
        </div>
        <div className="hint">
          {codex
            ? link
              ? 'Open the link, then click Done to confirm.'
              : 'Open this request in the Codex terminal.'
            : 'Done hands the request to ' + terminal + ' for Claude to complete.'}
        </div>
      </>
    )
  }
  const fields = inp.fields
  if (!fields)
    return (
      <>
        {heading}
        <pre>{JSON.stringify(inp.schema, null, 2)}</pre>
        <div className="row">{rest}</div>
        <div className="hint">
          Use <code>{terminal}</code> to fill in this form.
        </div>
      </>
    )
  function submit(form: HTMLFormElement) {
    const content: Record<string, unknown> = Object.create(null)
    form.querySelectorAll<HTMLInputElement | HTMLSelectElement>('[data-field]').forEach((el, i) => {
      const f = fields![i],
        keep = f.required || touched.current.has(i) || Object.hasOwn(f, 'default')
      let v: unknown
      if (el instanceof HTMLSelectElement) {
        const list = Array.from(el.selectedOptions)
          .filter((o) => o.value !== '')
          .map((o) => f.choices![+o.value].value)
        if (list.length || keep) v = el.multiple ? list : list[0]
      } else if (el.type === 'checkbox') {
        if (keep) v = el.checked
      } else if (el.value || f.default === '') v = el.type === 'number' ? el.valueAsNumber : el.value
      el.setCustomValidity(validation(f, v))
      if (v !== undefined) content[f.key] = v
    })
    if (form.reportValidity()) answer('accept', { content })
  }
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault()
        submit(e.currentTarget)
      }}
    >
      {heading}
      {fields.map((f, i) => {
        const id = 'elicitation-' + d.id + '-' + i
        const props = {
          id,
          'aria-describedby': f.description ? id + '-hint' : undefined,
          'data-field': i,
          onChange: () => touched.current.add(i),
        }
        const label = (
          <>
            {f.title}
            {f.required && <span className="hint"> (required)</span>}
          </>
        )
        const hint = f.description && (
          <div id={id + '-hint'} className="hint">
            {f.description}
          </div>
        )
        const multiple = f.type === 'array'
        const selected =
          f.choices?.flatMap((c, n) =>
            (Array.isArray(f.default) ? f.default : [f.default]).includes(c.value) ? [String(n)] : [],
          ) || []
        const type =
          ({ email: 'email', uri: 'url', date: 'date' } as Record<string, string>)[f.format || ''] ||
          (['number', 'integer'].includes(f.type) ? 'number' : 'text')
        return (
          <div key={f.key} className="elicitation-field">
            {f.type === 'boolean' && !f.choices ? (
              <>
                <label>
                  <input {...props} type="checkbox" defaultChecked={f.default === true} />
                  {label}
                </label>
                {hint}
              </>
            ) : (
              <>
                <label htmlFor={id}>{label}</label>
                {hint}
                {f.choices ? (
                  <select
                    {...props}
                    multiple={multiple}
                    size={multiple ? 3 : undefined}
                    defaultValue={multiple ? selected : selected[0] || ''}
                    required={!multiple && f.required}
                  >
                    {!multiple && <option value="">Choose…</option>}
                    {f.choices.map((c, n) => (
                      <option key={n} value={n}>
                        {c.title}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    {...props}
                    type={type}
                    required={f.required}
                    defaultValue={String(f.default ?? '')}
                    min={f.minimum}
                    max={f.maximum}
                    step={type === 'number' ? 'any' : undefined}
                    placeholder={f.format === 'date-time' ? 'YYYY-MM-DDThh:mm:ssZ' : ''}
                  />
                )}
              </>
            )}
          </div>
        )
      })}
      <div className="row">
        <button className="primary" data-tip="Submit these values to the requesting tool" type="submit">
          Accept
        </button>
        {rest}
      </div>
    </form>
  )
}
function Card({ s, d }: { s: Session; d: Dialog }) {
  const [message, set] = useState('')
  const busy = useStore((st) => st.busy['dialog:' + d.id])
  const answer: Answer = (action, extra) =>
    perform(s.sid, 'dialog:' + d.id, async () => {
      if (!useStore.getState().data?.dialogs.some((x) => x.id === d.id)) return
      const r = await post<{ submitted?: boolean; confirmed?: boolean }>('answer', {
        id: d.id,
        action,
        ...extra,
      })
      useStore.setState((st) => ({
        answered: { ...st.answered, [d.id]: r.submitted && r.confirmed === false ? 'pending' : 'done' },
      }))
    })
  const inp = d.input || {},
    plan = d.tool === 'ExitPlanMode'
  function body() {
    if (d.tool === 'elicitation') return <Elicitation d={d} s={s} answer={answer} />
    if (['AskUserQuestion', 'codex:question'].includes(d.tool)) return <Questions d={d} answer={answer} />
    if (d.tool === 'codex:permissions')
      return (
        <>
          <h3>Codex asks for extra permissions</h3>
          <pre>{JSON.stringify(inp, null, 1)}</pre>
          <div className="hint">Simmer can't grant these yet: answer in a Codex terminal (codex resume).</div>
        </>
      )
    if (['codex:command', 'codex:patch'].includes(d.tool)) {
      const net = inp.networkApprovalContext
      const offered =
        inp.availableDecisions == null
          ? ['accept', 'acceptForSession', 'decline']
          : Array.isArray(inp.availableDecisions)
            ? inp.availableDecisions
            : []
      const options = [
        ['accept', 'allow', 'Allow', 'primary', 'Permit this operation once'],
        ['acceptForSession', 'allow_session', 'Allow for this session', '', 'Permit matching operations for the rest of this session'],
        ['decline', 'deny', 'Deny', 'danger', 'Reject this operation and let the agent continue'],
        ['cancel', 'cancel', 'Cancel', '', 'Cancel the approval request'],
      ].filter(([wire]) => offered.includes(wire))
      return (
        <>
          <h3>
            Codex:{' '}
            {d.tool === 'codex:patch'
              ? 'Apply these file changes?'
              : net && !inp.command
                ? 'Allow this network request?'
                : 'Run this command?'}
          </h3>
          {inp.reason && <div>{inp.reason}</div>}
          {inp.command && <pre>{Array.isArray(inp.command) ? inp.command.join(' ') : inp.command}</pre>}
          {net && (
            <div>
              Network destination <code>{net.host}</code> {net.protocol}
            </div>
          )}
          {inp.cwd && <div className="hint">in {inp.cwd}</div>}
          {inp.grantRoot && <div className="hint">grants write access to {inp.grantRoot}</div>}
          <div className="row">
            {options.map(([, action, label, cls, tip]) => (
              <button key={action} className={cls} data-tip={tip} onClick={() => answer(action)}>
                {label}
              </button>
            ))}
            <span className="hint">
              {options.length
                ? 'first answer wins (a Codex terminal attached to it gets it too)'
                : 'Answer in the Codex terminal.'}
            </span>
          </div>
        </>
      )
    }
    return (
      <>
        {plan ? (
          <>
            <h3>Approve this plan?</h3>
            <div className="md" dangerouslySetInnerHTML={{ __html: md(inp.plan || '') }} />
            <textarea
              rows={2}
              placeholder="Feedback if you reject it (what to change)"
              value={message}
              onChange={(e) => set(e.target.value)}
            />
          </>
        ) : (
          <>
            <h3>Allow {d.tool}?</h3>
            <div>{inp.description || inp.command || inp.file_path || inp.url}</div>
            <pre>{JSON.stringify(inp, null, 1)}</pre>
            <input
              type="text"
              placeholder="Optional: why not / what to do instead"
              value={message}
              onChange={(e) => set(e.target.value)}
            />
          </>
        )}
        <div className="row">
          <button className="primary" data-tip={plan ? 'Approve this plan and let Claude start implementing it' : 'Permit this tool call'} onClick={() => answer('allow')}>
            {plan ? 'Approve plan' : 'Allow'}
          </button>
          <button className="danger" data-tip={plan ? 'Return the plan to Claude with your feedback' : 'Decline this tool call and send your feedback'} onClick={() => answer('deny', { message })}>
            {plan ? 'Reject with feedback' : 'Deny'}
          </button>
          <span className="hint">
            {plan
              ? 'first answer wins (terminal or here)'
              : 'mode: ' + (d.mode || '') + ' · first answer wins'}
          </span>
        </div>
      </>
    )
  }
  return (
    <div className={'card ' + (d.tool === 'elicitation' ? 'elicitation' : '')} data-dialog-card={d.id}>
      <fieldset disabled={busy} style={{ display: 'contents' }}>
        {body()}
      </fieldset>
      {busy && <span role="status">Submitting…</span>}
    </div>
  )
}
export function Dialogs({ s }: { s: Session }) {
  const d = useStore((st) => st.data?.dialogs.find((x) => x.sid === s.sid && !st.answered[x.id]))
  const pending = useStore((st) =>
    st.data?.dialogs.some((x) => x.sid === s.sid && st.answered[x.id] === 'pending'),
  )
  const picker = useStore((st) => st.picker[s.sid])
  const busy = useStore((st) => st.busy['esc:' + s.sid])
  useEffect(() => {
    if (!picker || s.status === 'waiting') return
    const timer = setTimeout(
      () => useStore.setState((st) => ({ picker: { ...st.picker, [s.sid]: false } })),
      5000,
    )
    return () => clearTimeout(timer)
  }, [picker, s.status, s.sid])
  if (d) return <Card key={d.id} d={d} s={s} />
  const fallback = <Fallback s={s} picker={!!picker} busy={!!busy} />
  if (pending)
    return (
      <div className="card" role="status">
        <h3>Answer submitted</h3>Waiting for Claude to confirm the answer.
      </div>
    )
  if (!picker && s.status !== 'waiting') return null
  if (!picker && s.kind === 'bg') return <TerminalQuestion s={s} fallback={fallback} />
  return fallback
}
function Fallback({ s, picker, busy }: { s: Session; picker: boolean; busy: boolean }) {
  const close = () => void interrupt(s, true)
  useEscape(close, s.kind === 'bg' && !busy)
  return (
    <div className="card">
      <h3>{picker ? 'Slash-command picker open' : 'Waiting for ' + (s.waiting_for || 'you')}</h3>
      <div className="hint">
        {picker
          ? ''
          : s.sess_hooks
            ? "A menu or dialog Simmer can't answer is open in the session (for example a slash-command picker). "
            : "This session wasn't started by Simmer, so its dialogs can only be answered in its terminal. "}
        Esc closes it. To answer it, open the terminal.
      </div>
      <div className="row">
        {s.kind === 'bg' && (
          <button data-tip="Close it in Claude’s terminal (Esc)" disabled={busy} onClick={close}>
            {busy ? 'Closing…' : 'Close'}
          </button>
        )}
        {(s.account || 'a') === 'a' && s.job && (
          <>
            <code>claude attach {s.job}</code>
            <button data-tip="Copy a command for opening this session in the terminal" onClick={() => navigator.clipboard.writeText('claude attach ' + s.job)}>Copy</button>
          </>
        )}
      </div>
    </div>
  )
}

type ScreenQuestion = { text: string; question: string; options: string[]; selected: number; fingerprint: string }
/** A question Claude asks only in its terminal, for example in auto mode. Read from the screen and answered there. */
function TerminalQuestion({ s, fallback }: { s: Session; fallback: React.ReactNode }) {
  const [q, set] = useState<ScreenQuestion | null>()
  const [error, fail] = useState('')
  const [sending, send] = useState(-1)
  const closing = useStore((st) => !!st.busy['esc:' + s.sid])
  const close = () => void interrupt(s, true)
  useEscape(close, !!q && sending < 0 && !closing)
  useEffect(() => {
    let live = true
    set(undefined)
    get<{ question: ScreenQuestion | null }>('/api/screen-question?' + new URLSearchParams({ sid: s.sid }))
      .then((r) => live && set(r.question))
      .catch(() => live && set(null))
    return () => {
      live = false
    }
  }, [s.sid, s.status])
  if (!q) return q === undefined ? <div className="card">Reading the question in Claude’s terminal…</div> : <>{fallback}</>
  async function answer(choice: number) {
    send(choice)
    fail('')
    try {
      await post('screen-answer', { sid: s.sid, choice, fingerprint: q!.fingerprint })
    } catch (e) {
      fail(failure(e))
      send(-1)
    }
  }
  return (
    <div className="card terminal-question">
      <h3>{q.question}</h3>
      {q.text && <pre className="terminal-question-text">{q.text}</pre>}
      <div className="row">
        {q.options.map((label, i) => (
          <button
            key={i}
            className={i === q.selected ? 'primary' : undefined}
            disabled={sending >= 0 || closing}
            data-tip={'Answer “' + label + '” in Claude’s terminal'}
            onClick={() => void answer(i)}
          >
            {sending === i ? 'Answering…' : label}
          </button>
        ))}
        <button disabled={sending >= 0 || closing} data-tip="Close it without an answer (Esc). Claude stops and waits for your message" onClick={close}>
          {closing ? 'Closing…' : 'Close'}
        </button>
      </div>
      <div className="hint">
        Claude asked this in its terminal, not through Simmer. The highlighted button is what Claude suggests.
      </div>
      {error && <div className="new-error">{error}</div>}
    </div>
  )
}
