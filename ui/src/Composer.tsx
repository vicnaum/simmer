import { StepCard } from './Step'
import { droppedPaths } from './text'
import { continueSession, repairSession } from './Restart'
import { DockPanel } from './Panels'
import { panel, resume, focusComposer, leaveSearchHistory, leftoverWork, closeSession } from './controls'
import { useLayoutEffect, useEffect, useRef, useState, memo } from 'react'
import { useStore, needs, load, save } from './store'
import { draft, addFiles, persist, refresh, restore, release, lease } from './drafts'
import { post, report, perform, notice } from './actions'
import { enqueue, inTransit } from './delivery'
import { interrupt, RewindCard } from './Edit'
import { Slim, SlimNudge } from './Slim'
import { FileChip } from './Outgoing'
import { AnswersAlong } from './Asks'
import { current, sendAnswers } from './questions'
import { now, usd } from './format'
import { configure, modelLabel } from './Settings'
import type { Session } from './types'

declare global {
  interface Window {
    sessInsertPaths?: (paths: string[]) => boolean
  }
}
if (typeof window !== 'undefined')
  window.sessInsertPaths = (paths) => {
    const t = document.querySelector<HTMLTextAreaElement>('#input')
    if (!t || t.readOnly || t.disabled || !paths.length) return false
    const quote = (p: string) =>
      /^[A-Za-z0-9_@%+=:,./-]+$/.test(p) ? p : "'" + p.replaceAll("'", "'\"'\"'") + "'"
    const { value, selectionStart: start, selectionEnd: end } = t
    t.focus()
    t.setRangeText(droppedPaths(value.slice(0, start), paths.map(quote), value.slice(end)), start, end, 'end')
    t.dispatchEvent(new Event('input', { bubbles: true }))
    return true
  }
function resize(t: HTMLTextAreaElement) {
  const mirror = t.previousElementSibling as HTMLElement,
    measure = t.parentElement!.parentElement!.querySelector(
      'textarea.composer-measure',
    ) as HTMLTextAreaElement
  measure.style.width = t.getBoundingClientRect().width + 'px'
  measure.value = t.value
  const h = measure.scrollHeight + measure.offsetHeight - measure.clientHeight
  if (t.style.height !== h + 'px') t.style.height = h + 'px'
  if (!mirror.hidden) {
    mirror.style.width = t.clientWidth + 'px'
    mirror.style.height = t.clientHeight + 'px'
    mirror.scrollTop = t.scrollTop
  }
}
const Editor = memo(function Editor({
  s,
  placeholder,
  disabled,
  label,
}: {
  s: Session
  placeholder: string
  disabled: boolean
  label: string
}) {
  const rev = useStore((state) => state.draftRevision[s.key])
  const d = draft(s)
  const [text, set] = useState(d.text),
    [ime, composing] = useState(false)
  const input = useRef<HTMLTextAreaElement>(null),
    file = useRef<HTMLInputElement>(null)
  const scheduled = useRef(0)
  function capture() {
    const t = input.current!
    d.cursor = [t.selectionStart, t.selectionEnd, t.selectionDirection]
    d.scrollTop = t.scrollTop
    d.height = t.offsetHeight
    clearTimeout(scheduled.current)
    scheduled.current = window.setTimeout(() => persist(s), 150)
  }
  useLayoutEffect(() => {
    const t = input.current!
    if (t.value !== d.text) {
      t.value = d.text
      set(d.text)
      if (d.cursor) t.setSelectionRange(...d.cursor)
    }
    resize(t)
  }, [rev, text, ime])
  useLayoutEffect(() => {
    const t = input.current!
    focusComposer(s.sid)
    if (d.cursor) t.setSelectionRange(...d.cursor)
    if (d.height) t.style.height = d.height + 'px'
    t.scrollTop = d.scrollTop || 0
    lease('draft:' + s.key, s.sid, d.attachments)
    let width = t.clientWidth
    const observer = new ResizeObserver(() => {
      if (t.clientWidth !== width) {
        width = t.clientWidth
        resize(t)
      }
    })
    observer.observe(t)
    const flush = () => persist(s)
    window.addEventListener('pagehide', flush)
    return () => {
      clearTimeout(scheduled.current)
      observer.disconnect()
      window.removeEventListener('pagehide', flush)
      flush()
    }
  }, [s.key, s.sid])
  function send() {
    if (disabled || ime) return
    const prepared = current(s)
    // A command must stay alone in its message: the answers wait for the next one.
    if ((prepared.ready.length || prepared.notneeded.length) && !/^\s*[/!#]/.test(d.text)) {
      void sendAnswers(s, { read: () => ({ text: d.text, attachments: d.attachments }), sent: clear })
      return
    }
    if (!d.text.trim() && !d.attachments.length) return
    const { text, attachments } = d
    if (!enqueue(s, text, attachments)) return
    leaveSearchHistory(s)
    clear()
  }
  function clear() {
    Object.assign(d, { text: '', attachments: [], cursor: [0, 0, 'none'], scrollTop: 0, height: undefined })
    refresh(s)
    input.current?.focus({ preventScroll: true })
    requestAnimationFrame(() => {
      if (input.current) {
        const box = document.querySelector('.conv')
        if (box) box.scrollTop = box.scrollHeight
      }
    })
  }
  useEffect(() => {
    const drag = (e: DragEvent) => {
      if (e.dataTransfer?.types.includes('Files')) e.preventDefault()
    }
    const drop = (e: DragEvent) => {
      if (!e.dataTransfer?.files.length || document.querySelector('dialog[open]')) return
      e.preventDefault()
      addFiles(s, Array.from(e.dataTransfer.files))
    }
    document.addEventListener('dragover', drag)
    document.addEventListener('drop', drop)
    return () => {
      document.removeEventListener('dragover', drag)
      document.removeEventListener('drop', drop)
    }
  }, [s.key, s.sid])
  const quote = !ime && /^>(?: |$)/m.test(text)
  return (
    <>
      {!!d.attachments.length && (
        <div className="thumbs">
          {d.attachments.map((a, i) => (
            <div key={i}>
              <FileChip a={a} />
              <button
                aria-label={'Remove ' + a.name}
                data-tip={'Remove ' + a.name + ' from this draft'}
                onClick={() => {
                  release(a)
                  d.attachments.splice(i, 1)
                  refresh(s)
                }}
              >
                ×
              </button>
            </div>
          ))}
        </div>
      )}
      {s.cli !== 'codex' && s.running && (
        <div
          id="slash-hints"
          className="hint slash-hints"
          aria-live="polite"
          hidden={!/^\/(?:[a-z-]*|(?:model|effort)[ \t]+[^\n]*)?$/i.test(text.trimStart())}
        >
          <code>/model &lt;name&gt;</code>
          <code>/effort &lt;level&gt;</code>
          <code>/compact [instructions]</code>
          <span>
            Sending <code>/model</code> or <code>/effort</code> from the composer also changes saved defaults.
          </span>
        </div>
      )}
      <AnswersAlong s={s} />
      <div className="composer">
        <button
          data-tip="Attach images or files"
          aria-label="Attach images or files"
          onClick={() => file.current?.click()}
        >
          ＋
        </button>
        <textarea className="composer-measure" aria-hidden="true" tabIndex={-1} readOnly />
        <div className="composer-editor">
          <div className="composer-mirror" id="composer-mirror" aria-hidden="true" hidden={!quote}>
            {quote &&
              text.split('\n').map((line, i) => (
                <div key={i} className={/^>(?: |$)/.test(line) ? 'composer-quote-line' : ''}>
                  {line || <br />}
                </div>
              ))}
          </div>
          <textarea
            id="input"
            data-owner={s.sid}
            ref={input}
            rows={1}
            autoCorrect="off"
            autoCapitalize="off"
            placeholder={placeholder}
            defaultValue={d.text}
            onInput={(e) => {
              d.text = e.currentTarget.value
              set(d.text)
              capture()
              leaveSearchHistory(s)
            }}
            onSelect={capture}
            onScroll={(e) => {
              e.currentTarget.previousElementSibling!.scrollTop = e.currentTarget.scrollTop
              capture()
            }}
            onCompositionStart={() => composing(true)}
            onCompositionEnd={() => composing(false)}
            onPaste={(e) => {
              if (e.clipboardData.files.length) {
                e.preventDefault()
                addFiles(s, Array.from(e.clipboardData.files))
              }
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && !ime) {
                e.preventDefault()
                send()
              }
            }}
          />
        </div>
        <button
          className="primary"
          data-act="send"
          data-tip={d.attachments.some((a) => a.upload)
            ? 'Send once the attachments finish uploading (Enter)'
            : label === 'Queue'
              ? 'Send once this session is ready for another message (Enter)'
              : label === 'Wake & send'
                ? 'Reopen this session and send the message (Enter)'
                : 'Send the draft to this session (Enter)'}
          disabled={disabled}
          onClick={send}
        >
          {d.attachments.some((a) => a.upload) ? 'Send after upload' : label}
        </button>
      </div>
      <input
        type="file"
        id="file"
        ref={file}
        multiple
        hidden
        onChange={(e) => {
          addFiles(s, Array.from(e.target.files || []))
          e.target.value = ''
        }}
      />
    </>
  )
})
export function SessionOffer({ s, terminal }: { s: Session; terminal: boolean }) {
  const storage = 'sess.session-offer:' + s.sid
  const [hidden, hide] = useState(() => load(storage, false))
  const waiting = useStore((st) => !!st.data && needs(s, st.data))
  const busy = useStore((st) => st.busy['life:' + s.key] || st.busy['restart:' + s.key] || st.busy['resume:' + s.sid])
  const moving = useStore((st) => st.panel?.kind === 'move' && st.panel.key === s.key)
  const conversion = useStore((st) => st.conversions[s.sid])
  const recover = !s.running && !!conversion?.error
  if (!recover && (hidden || moving || (!conversion?.progress && (!s.running || (!terminal && s.sess_hooks))))) return null
  const reason = conversion?.progress || (busy ? 'Working…' : recover ? ''
    : waiting ? 'Answer the waiting dialog first.'
    : s.status !== 'idle' && (terminal || !leftoverWork(s)) ? 'Available when Claude is idle.'
    : terminal && s.pending?.length ? 'Waiting for ' + s.pending.join(', ')
    : !terminal && !s.job ? 'Waiting for the background job.' : '')
  return (
    <section className="card session-offer">
      <div>
        <strong>{recover ? 'The session stopped.' : terminal ? 'This session runs in a terminal.' : 'This session was started without Simmer.'}</strong>
        {!recover && <div>{terminal
          ? 'Continue it here to write to it, get question cards and answer its dialogs. The terminal window is no longer needed.'
          : 'Restart it to get question cards and to answer its dialogs here. The conversation stays.'}</div>}
        {conversion?.error && <div role="alert">{conversion.error}</div>}
        {reason && <div role="status">{reason}</div>}
      </div>
      <button className="primary" disabled={!!reason} onClick={() =>
        terminal || recover ? continueSession(s, recover) : repairSession(s)}>
        {recover ? 'Start again' : terminal ? 'Continue it here' : 'Restart with Simmer’s features'}
      </button>
      {!recover && <button disabled={!!conversion?.progress} onClick={() => { save(storage, true); hide(true) }}>Not now</button>}
    </section>
  )
}

export function Composer({ s }: { s: Session }) {
  const { sid } = s
  const codex = s.cli === 'codex',
    terminal = !codex && s.running && s.kind !== 'bg',
    working = s.status === 'busy'
  const blocked = useStore((st) => st.picker[sid] || (!!st.data && needs(s, st.data)))
  const confirmation = useStore((st) => st.local[sid]?.find((i) => i.state === 'confirm'))
  const status = useStore((st) => st.notices[sid])
  const trust = useStore((st) => st.trust[sid])
  const disabled = useStore((st) => !!(st.busy['resume:' + sid] || st.busy['edit:' + sid]))
  const step = useStore((st) => !!st.steps[sid])
  const slim = useStore((st) => st.slim === sid)
  const show = (v: boolean) => useStore.setState({ slim: v ? sid : '' })
  const [dismissed, dismiss] = useState<number>()
  const [returning, setReturning] = useState(false)
  const downgradedAt = s.downgraded?.at
  useEffect(() => setReturning(false), [sid, downgradedAt])
  useEffect(() => {
    // A refused switch must not leave the button dead.
    if (!returning || working) return
    const timer = setTimeout(() => setReturning(false), 20000)
    return () => clearTimeout(timer)
  }, [returning, working])
  const saved = s.box_saved
  const settle = (use: boolean) =>
    perform(sid, 'box:' + sid, async () => {
      if (!saved) return
      dismiss(saved.at)
      if (use) restore(s, saved.text)
      try {
        await post('box-dismiss', { sid, at: saved.at })
      } catch (e) {
        if (!use) dismiss(undefined)
        throw e
      }
    })
  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (
        event.key !== 'Escape' ||
        event.defaultPrevented ||
        event.isComposing ||
        document.querySelector('dialog[open],#lightbox,#ctxmenu,#rename-input') ||
        (event.target as Element)?.matches?.('input,textarea:not(#input),select')
      )
        return
      const cancel = Array.from(
        document.querySelectorAll<HTMLButtonElement>('.outgoing [data-act="ob-cancel"]:enabled'),
      ).at(-1)
      if (cancel) {
        event.preventDefault()
        if (cancel.closest<HTMLElement>('.outgoing')?.dataset.owner === sid) cancel.click()
      } else if (!terminal && ((s.running && working) || inTransit(sid))) {
        event.preventDefault()
        void interrupt(s)
      }
    }
    document.addEventListener('keydown', escape)
    return () => document.removeEventListener('keydown', escape)
  }, [s, working, terminal])
  const cold = !s.running && !codex
  const placeholder = cold
    ? 'Not running' + (s.state === 'parked' ? ' (parked)' : '') + ': write to wake it up (Enter sends)'
    : blocked
      ? (codex ? 'A request' : 'A dialog') + " is open: messages wait until it's answered"
      : working
        ? (codex ? 'Codex' : 'Claude') +
          ' is working: messages queue until the turn ends' +
          (codex ? '' : ' (Send now on a queued one hands it over mid-turn)')
        : codex
          ? 'Message Codex… (Enter to send)'
          : 'Message ' + s.title + '… (Enter to send, Shift+Enter for a new line, paste images)'
  return (
    <>
      {s.downgraded && s.running && (
        <div className="card downgraded" role="alert">
          <h3>This session now runs on {modelLabel(s.downgraded.to)}</h3>
          <div className="hint">
            Claude's safeguards flagged something in it{s.downgraded.category ? ' (' + s.downgraded.category + ')' : ''} and moved the whole
            session away from {modelLabel(s.downgraded.from)}. If that just happened, Simmer ends the turn as soon as no command or edit is
            running, goes back to {modelLabel(s.downgraded.from)} and has the work in between checked. To stay on{' '}
            {modelLabel(s.downgraded.to)}, choose it in the model menu.
          </div>
          <div className="row">
            <button
              className="primary"
              disabled={returning}
              onClick={() => {
                setReturning(true)
                void configure(s, 'model', s.downgraded!.from)
              }}
            >
              {!returning
                ? 'Back to ' + modelLabel(s.downgraded.from)
                : working
                  ? 'Switches to ' + modelLabel(s.downgraded.from) + ' when this turn ends'
                  : 'Switching to ' + modelLabel(s.downgraded.from) + '…'}
            </button>
            {s.downgraded.account && (
              <button
                data-tip="That account is in Anthropic’s security program, so legitimate security work should not be flagged there"
                onClick={() =>
                  panel({ kind: 'continue-account', key: s.key, target: s.sid, account: s.account || 'a', destination: s.downgraded!.account! })
                }
              >
                Continue on {s.downgraded.account.toUpperCase()}…
              </button>
            )}
          </div>
        </div>
      )}
      {saved && dismissed !== saved.at && (
        <div className="card" role="status">
          <h3>Text found in Claude's input box</h3>
          <div className="hint">It was there before your message, so Simmer set it aside to send yours.</div>
          <pre>{saved.text}</pre>
          <div className="row">
            <button className="primary" data-tip="Restore the saved text to the draft for editing" onClick={() => settle(true)}>
              Put in message box
            </button>
            <button data-tip="Remove the saved text from this notice" onClick={() => settle(false)}>Dismiss</button>
          </div>
        </div>
      )}
      <DockPanel s={s} />
      {trust && (
        <button
          data-tip="Approve access to this workspace for Claude"
          onClick={() =>
            perform(sid, 'trust:' + sid, async () => {
              const r = await post('trust-workspace', trust)
              report(sid, { ...r, trust_status: r.trust_status || 'Workspace trusted.' })
            })
          }
        >
          Trust workspace {trust.cwd}
        </button>
      )}
      <RewindCard s={s} blocked={blocked} />
      <StepCard s={s} />
      {!step && !confirmation && !slim && !terminal && <SlimNudge s={s} blocked={blocked} />}
      {!step && (confirmation || slim) && (
        <Slim
          key={'slim:' + (confirmation?.id || sid)}
          s={s}
          item={confirmation}
          close={() => show(false)}
          blocked={blocked}
        />
      )}
      {!codex && (
        <SessionOffer key={'offer:' + sid} s={s} terminal={terminal} />
      )}
      {!terminal && (
        <Editor
          s={s}
          placeholder={placeholder}
          disabled={disabled || step}
          label={step ? 'Wait…' : cold ? 'Wake & send' : working || blocked ? 'Queue' : 'Send'}
        />
      )}
      <div className="status">
        <span id="sendmsg" role="status">
          {status || (!terminal && s.running && !codex && !s.sess_hooks ? 'started without Simmer' : '')}
        </span>
        <span>
          {codex ? (
            'codex · ' + (s.model || '') + (s.running ? '' : ' · not loaded (sending loads it)')
          ) : cold ? (
            <>
              {s.bg_state ? 'continues its background job' : 'starts as a background session in Simmer'}
              {s.ctx ? ' · wake ≈ ' + usd(s.cost.turn_cold, s.account) : ''} ·{' '}
              <a
                href="#"
                onClick={(e) => {
                  e.preventDefault()
                  void resume(s)
                }}
              >
                resume without sending
              </a>
            </>
          ) : terminal ? (
            ''
          ) : s.warm_until > now() ? (
            'warm · ≈' + usd(s.cost.turn_warm, s.account)
          ) : (
            'cold · ≈' + usd(s.cost.turn_cold, s.account)
          )}
        </span>
      </div>
    </>
  )
}
/** Always in the bar: greyed out with the reason while it can't run, instead of disappearing. */
function SlimButton({ s, sending }: { s: Session; sending: boolean }) {
  const blocked = useStore((st) => st.picker[s.sid] || (!!st.data && needs(s, st.data)))
  const reason = blocked
    ? 'Answer the open question first'
    : sending
      ? 'Wait until your message is delivered'
      : leftoverWork(s)
        ? ''
        : (s.running && s.status !== 'idle') || s.in_flight
          ? 'Available when Claude has finished this turn'
          : (s.holders || 0) > 1
            ? 'This session is open in more than one place. Close the other one first'
            : ''
  return (
    <span data-tip={
        reason ||
        'Make a smaller copy of this session and continue in it' +
          (leftoverWork(s) ? '. Background work is still running and would be stopped' : '')
      }>
      <button
        disabled={!!reason}
        style={reason ? { pointerEvents: 'none' } : undefined}
        onClick={() => useStore.setState({ slim: s.sid })}
      >
        Slim…
      </button>
    </span>
  )
}
export function SendButtons({ s }: { s: Session }) {
  const { sid } = s
  const stopping = useStore((st) => st.busy['esc:' + sid])
  const busy = useStore(
    (st) => st.busy['resume:' + sid] || st.local[sid]?.some((i) => i.locked || i.state === 'confirm'),
  )
  // Esc stops only the answer. Once it has ended, what still runs is background work that only closing stops.
  const activity = useStore((st) => st.conversations[sid]?.activity)
  const closing = useStore((st) => !!st.busy['life:' + s.key])
  const leftover =
    s.cli === 'claude' &&
    s.kind === 'bg' &&
    s.running &&
    s.status === 'busy' &&
    !!activity?.turn_ended &&
    !activity.in_flight &&
    !!((activity.agents || []).some((a) => !a.finished) || activity.tasks?.length || activity.background_tasks)
  return (
    <>
      {leftover && !stopping ? (
        <button
          data-tip="The answer has ended, but subagents or commands it started still run. Esc can't stop them: closing the session does, and keeps the conversation."
          disabled={closing}
          onClick={() => closeSession(s)}
        >
          ■ Stop background work…
        </button>
      ) : (
        ((((s.kind === 'bg' && s.running) || s.cli === 'codex') && s.status === 'busy') || stopping) && (
          <button disabled={stopping} data-tip="Interrupt the running turn (Esc)" onClick={() => interrupt(s)}>
            {stopping ? 'Stopping turn…' : '■ Stop turn'}
          </button>
        )
      )}
      {!s.running && (
        <button data-tip="Resume this session in the background without sending a message" disabled={busy} onClick={() => resume(s)}>
          Resume
        </button>
      )}
      {s.cli === 'claude' && <SlimButton s={s} sending={!!busy} />}
    </>
  )
}
