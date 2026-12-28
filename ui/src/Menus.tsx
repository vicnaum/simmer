import {
  cloneElement,
  isValidElement,
  type MouseEvent,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { useStore, preferences, needs } from './store'
import { accountsOf, now } from './format'
import { failure, perform, notice, post } from './actions'
import { configure } from './Settings'
import { startEditing } from './EditMode'
import {
  startNew,
  keep,
  open,
  relation,
  adopt,
  projectAction,
  askArchive,
  closeSession,
  parkNotes,
  menu,
  toggleSessionFold,
  rename,
  terminal,
  canOpenTerminal,
  command,
  hasMove,
  canHold,
  panel,
  leftoverWork,
} from './controls'
import type { Session, Project } from './types'
export function Name({
  row,
  children,
  where,
}: {
  row: Session | Project
  children: ReactNode
  where: string
}) {
  const key = where + ('sid' in row ? row.key : row.cwd)
  const editing = useStore((s) => s.rename === key)
  const done = useRef(false)
  if (!editing) {
    const onDoubleClick = (event: MouseEvent) => {
      event.preventDefault()
      event.stopPropagation()
      done.current = false
      useStore.setState({ rename: key })
    }
    return isValidElement<{ onDoubleClick?: typeof onDoubleClick }>(children) ? (
      cloneElement(children, { onDoubleClick })
    ) : (
      <span style={{ display: 'contents' }} onDoubleClick={onDoubleClick}>
        {children}
      </span>
    )
  }
  const current = 'sid' in row ? row.title : row.name === row.folder ? '' : row.name
  function finish(value?: string) {
    if (done.current) return
    done.current = true
    useStore.setState({ rename: undefined })
    if (value !== undefined && value !== current)
      void rename(row, Array.from(value.trim().replace(/\s+/gu, ' ')).slice(0, 80).join(''))
  }
  return (
    <input
      className="rename"
      id="rename-input"
      autoFocus
      defaultValue={current}
      onFocus={(e) => {
        done.current = false
        e.currentTarget.select()
      }}
      onClick={(e) => e.stopPropagation()}
      onBlur={(e) => finish(e.currentTarget.value)}
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing) return
        if (e.key === 'Escape' || e.key === 'Enter') {
          e.preventDefault()
          e.stopPropagation()
          finish(e.key === 'Enter' ? e.currentTarget.value : undefined)
        }
      }}
    />
  )
}
export function MoreActions({ s }: { s: Session }) {
  const expanded = useStore((state) => state.context?.dock && state.context.session === s.key)
  return (
    <button
      id="session-more"
      aria-label="Session actions"
      aria-expanded={!!expanded}
      aria-controls={expanded ? 'ctxmenu' : undefined}
      data-tip="More actions for this session"
      onClick={(event) => {
        if (expanded) useStore.setState({ context: undefined })
        else menu(event, { session: s.key, dock: true })
      }}
    >
      …
    </button>
  )
}
export function continueRestriction(s: Session, _waiting: boolean, busy: boolean) {
  // Running work never blocks Continue: the dialog lists it and offers "Stop it and continue".
  if (s.running && s.kind !== 'bg' || (s.holders || 0) > 1) return 'Close the terminal or other session holder first.'
  if (busy) return 'Finish the pending action first.'
  return ''
}

/** What "Stop it and continue" would stop: a turn, background work, a waiting dialog, unsent messages. */
export function continueWork(s: Session, waiting: boolean) {
  const unsent = (s.outbox || []).filter((m) => !['delivered', 'handed', 'cancelled'].includes(m.state)).length
  return [
    (s.in_flight || (s.running && !['idle', 'shell'].includes(s.status))) && 'the current turn',
    s.pending?.length ? 'background work (' + s.pending.join(', ') + ')' : s.running && s.status === 'shell' && 'background commands',
    waiting && 'a waiting dialog',
    unsent && (unsent === 1 ? '1 unsent message' : unsent + ' unsent messages'),
  ].filter((x): x is string => !!x)
}

export function Context() {
  const ctx = useStore((st) => st.context)
  const s = useStore((st) => (ctx?.session ? st.data?.sessions[ctx.session] : undefined))
  const p = useStore((st) => (ctx?.project ? st.data?.projects[ctx.project] : undefined))
  const parent = useStore((st) => s?.parent ? st.data?.sessions[s.parent] : undefined)
  const configuring = useStore((st) => s && st.busy['config:' + s.sid])
  const sending = useStore((st) => !!s && !!st.local[s.sid]?.some((item) => item.locked))
  const plan = useStore((st) => (s ? st.conversations[s.sid]?.activity?.plan : undefined))
  const busy = useStore((st) => s ? st.busy['life:' + s.key] ||
    st.busy['archive:' + s.key] || st.busy['archive-check:' + s.key] : false)
  const waiting = useStore((st) => !!s && !!st.data && needs(s, st.data))
  const pending = useStore((st) => !!s && !!(st.picker[s.sid] || st.busy['resume:' + s.sid] || st.busy['continue-account:' + s.key]))
  const models = useStore((st) => st.data?.codex_models)
  const account = s?.account || 'a'
  const accounts = useStore((st) => accountsOf(st.data?.usage).join(''))
  // Without a second account the line shows what to set up.
  const others = (accounts.replace(account, '') || (account === 'a' ? 'b' : 'a')).split('')
  const checkSid = s?.cli === 'claude' ? s.sid : ''
  const [checks, setChecks] = useState<Record<string, { reason?: string }>>({})
  const restriction = (to: string) => s && (continueRestriction(s, waiting, !!busy || sending || pending)
    || (checks[to + s.sid] ? checks[to + s.sid].reason : 'Checking Claude ' + to.toUpperCase() + '…'))
  const targets = others.join('')
  useEffect(() => {
    setChecks({})
    if (!checkSid) return
    let active = true
    for (const target of targets) {
      const answer = (reason?: string) => { if (active) setChecks((old) => ({ ...old, [target + checkSid]: { reason } })) }
      post<{ reason?: string }>('continue-status', { account, target, sid: checkSid }).then(
        ({ reason }) => answer(reason), (e) => answer(failure(e)))
    }
    return () => { active = false }
  }, [checkSid, account, targets])
  const ref = useRef<HTMLDivElement>(null)
  const close = () => useStore.setState({ context: undefined })
  useLayoutEffect(() => {
    const el = ref.current
    if (!ctx || !el) return
    el.style.left = Math.max(8, Math.min(innerWidth - el.offsetWidth - 8, ctx.x)) + 'px'
    const top = ctx.dock && ctx.y + el.offsetHeight > innerHeight - 8
      ? document.getElementById('session-more')!.getBoundingClientRect().top - el.offsetHeight - 4
      : ctx.y
    el.style.top = Math.max(8, Math.min(innerHeight - el.offsetHeight - 8, top)) + 'px'
    if (ctx.dock) el.querySelector<HTMLButtonElement>('button:enabled')?.focus({ preventScroll: true })
  }, [ctx])
  useEffect(() => {
    if (!ctx) return
    const outside = (e: Event) => {
      if (e.type === 'pointerdown' && ctx.dock && (e.target as Element).closest('#session-more')) return
      if (!ref.current?.contains(e.target as Node)) close()
    }
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        close()
        if (ctx.dock) document.getElementById('session-more')?.focus()
      }
      if (ctx.dock && (e.key === 'ArrowDown' || e.key === 'ArrowUp') && ref.current?.contains(document.activeElement)) {
        const items = Array.from(ref.current.querySelectorAll<HTMLButtonElement>('button:enabled'))
        const index = items.indexOf(document.activeElement as HTMLButtonElement)
        e.preventDefault()
        items[(index + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus()
      }
    }
    document.addEventListener('keydown', key, true)
    document.addEventListener('pointerdown', outside, true)
    window.addEventListener('scroll', outside, true)
    window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('keydown', key, true)
      document.removeEventListener('pointerdown', outside, true)
      window.removeEventListener('scroll', outside, true)
      window.removeEventListener('resize', close)
    }
  }, [ctx])
  if (!ctx || (!p && !s)) return null
  const { data } = useStore.getState()
  const action = (label: string, run: () => unknown, hint = '', disabled = false, tip?: string) => (
    <button
      key={label}
      disabled={disabled}
      data-tip={tip}
      onClick={() => {
        close()
        run()
      }}
    >
      {label}
      {hint && <span className="mh">{hint}</span>}
    </button>
  )
  const copy = (label: string, text: string, hint = '') =>
    action(
      label,
      () =>
        perform(s?.sid || p!.cwd, 'copy', async () => {
          await navigator.clipboard.writeText(text)
          notice(s?.sid || p!.cwd, 'Copied')
        }),
      hint,
      false,
      'Put ' + label.slice(5).toLowerCase() + ' on the clipboard',
    )
  const group = p && useStore.getState().sidebar.groups[p.cwd]
  const toggle = (path: string, closed: boolean) =>
    preferences({ projectClosed: { ...useStore.getState().prefs.projectClosed, [path]: closed } })
  const toggleAll = (closed: boolean) =>
    preferences({ projectClosed: Object.fromEntries((data?.order || []).map((path) => [path, closed])) })
  return (
    <div id="ctxmenu" className="ctxmenu" ref={ref}>
      {p && (
        <>
          {action('New session here…', () => startNew(p.cwd), '', false, 'Use this project folder for a new conversation')}
          {action('Rename…', () => useStore.setState({ rename: 'project:' + p.cwd }), '', false, 'Set the name shown in the sidebar')}
          {p.name !== p.folder && action('Reset name', () => rename(p, ''), p.folder, false, 'Use the folder name in the sidebar')}
          <div className="msep" />
          {group && action(group.closed ? 'Expand' : 'Collapse', () => toggle(p.cwd, !group.closed), '', false, group.closed ? 'Show the sessions in this project' : 'Fold the sessions under the project header')}
          {action('Expand all projects', () => toggleAll(false), '', false, 'Open every project in the list')}
          {action('Collapse all projects', () => toggleAll(true), '', false, 'Fold every project in the list')}
          {group?.folds.map(({ kind, open }) =>
            action((open ? 'Hide ' : 'Show ') + kind + ' sessions', () => {
              if (!open && group.closed) toggle(p.cwd, false)
              toggleSessionFold(p.cwd, kind)
            }, '', false, open ? 'Fold these sessions into the summary line' : 'Open these sessions below the summary line'),
          )}
          {action(p.starred ? 'Unstar project' : 'Star project', () =>
            projectAction(p, { starred: !p.starred }), '', false,
            p.starred ? 'Let activity determine whether the project stays listed' : 'Keep this project listed even when quiet',
          )}
          {action(p.archived ? 'Unarchive project' : 'Archive project', () =>
            projectAction(p, { archived: !p.archived }), '', false,
            p.archived ? 'Return the project to its regular state' : 'Mark the project as archived while keeping its conversations',
          )}
          <div className="msep" />
          {copy('Copy folder path', p.cwd, p.short)}
        </>
      )}
      {s && (
        <>
          {(canHold(s) || s.hold_until > now()) &&
            action('Keep warm until…', () => panel({ kind: 'hold', key: s.key }), '', false, 'Choose when to stop keeping the context cached')}
          {s.cli === 'claude' &&
            !needs(s, data!) &&
            !sending &&
            !useStore.getState().picker[s.sid] &&
            !useStore.getState().busy['resume:' + s.sid] &&
            (!s.running || s.status === 'idle' || leftoverWork(s)) &&
            !s.in_flight &&
            (s.holders || 0) <= 1 &&
            action('Slim…', () => {
              open(s)
              useStore.setState({ slim: s.sid })
            }, '', false, 'Make a smaller fork and resume it in the background')}
          {s.cli === 'claude' &&
            others.map((to) => action('Continue on ' + to.toUpperCase() + '…', () => {
              open(s)
              panel({ kind: 'continue-account', key: s.key, target: s.sid, account, destination: to })
            }, '', !!restriction(to), restriction(to) || 'Choose how much conversation to carry over to Claude ' + to.toUpperCase()))}
          {s.cli === 'claude' &&
            action('Restart with…', () => panel({ kind: 'restart', key: s.key, target: s.sid }), '',
              !s.job || (s.running && s.kind !== 'bg') || !!busy || sending || (s.holders || 0) > 1,
              !s.job || (s.running && s.kind !== 'bg') ? 'Requires a Claude background job'
                : (s.holders || 0) > 1 ? 'Multiple processes hold this session'
                : busy || sending ? 'Wait for the current action to finish'
                : 'Restart this session with a different permission mode')}
          {plan &&
            action('Show plan', () => {
              open(s)
              useStore.setState((st) => ({ planShown: { ...st.planShown, [s.sid]: plan.born ?? plan.mtime } }))
            }, '', false, "Show the plan Claude wrote for review, also after it was started or hidden")}
          {action('Open in terminal', () => terminal(s), '', !canOpenTerminal(s),
            canOpenTerminal(s) ? 'Open this conversation in a separate terminal window' : 'This Claude session has no background job to attach to')}
          {command(s) && copy('Copy command', command(s), command(s))}
          {s.card && action('Park notes', () => parkNotes(s), '', false, 'Read the notes saved when this session was parked')}
          {s.cli === 'codex' && s.daybreak_availability === 'available' &&
            action(s.daybreak_enabled ? 'Turn off Daybreak' : 'Turn on Daybreak',
              () => configure(s, 'daybreak', !s.daybreak_enabled), '', !!configuring || sending, 'Change whether this thread uses Daybreak on future turns')}
          {s.cli === 'codex' && s.daybreak_availability === 'enrollmentRequired' &&
            action('Daybreak', () => {}, 'enrollment required', true, 'Enroll in Daybreak before enabling it')}
          {s.cli === 'codex' && !['available', 'enrollmentRequired'].includes(s.daybreak_availability || '') &&
            action('Daybreak', () => {}, 'not for this model', true,
              'OpenAI does not offer Daybreak for this model. Choose another one in the model menu, for example ' +
                (models?.filter((m) => m.daybreakAvailability === 'available').slice(0, 2).map((m) => m.displayName).join(' or ') || 'an older one'))}
          <div className="msep" />
          {action('Rename…', () => useStore.setState({ rename: (ctx.dock ? 'dock:' : 'row:') + s.key }), '', false, 'Choose the title shown for this conversation')}
          {s.named_by && action('Reset name', () => rename(s, ''), s.orig_title?.slice(0, 30), false, 'Restore the original conversation title')}
          {!(s.agent_only && s.role === 'worker') && action(s.kept ? 'Unstar session' : 'Star session', () => keep(s), '', false, s.kept ? 'Let activity determine where this session appears' : 'Keep this session visible in its project')}
          {s.cli === 'claude' &&
            action('Move to project…', () => panel({ kind: 'move-project', key: s.key }), '', false, 'Choose a different project folder for this session')}
          {s.cli === 'claude' &&
            action('Edit messages…', () => { open(s); startEditing(s.sid) }, '', false, 'Correct earlier messages, yours or Claude’s, and keep everything after them')}
          {s.cli === 'claude' &&
            action('Fork for a task…', () => { open(s); panel({ kind: 'fork', key: s.key }) }, '', false, 'Start a new session for another task, with context from this one')}
          {parent && s.parent_chosen
            ? action('Take out of "' + parent.title + '"', () => adopt(s, null), '', false,
                'Show it as its own session again. To nest a session, drag it onto another one.')
            : parent && action(s.role === 'worker' ? 'Show as its own session' : 'Show under "' + parent.title + '"',
                () => relation(s), '', false, 'Change where this worker appears in the sidebar')}
          {copy('Copy session id', s.sid.replace(/^codex:/, ''))}
          {(s.account || 'a') === 'a' && !canOpenTerminal(s) &&
            copy('Copy resume command', "cd '" + s.cwd.replaceAll("'", "'\\''") + "' && claude -r " + s.sid)}
          <div className="msep" />
          {action(s.state === 'done' ? 'Unarchive session' : 'Archive session', () => askArchive(s), '', busy,
            s.state === 'done' ? 'Return this conversation to the project’s regular sessions' : 'File this conversation with the project’s archived sessions')}
          {s.running &&
            action('Close session', () => closeSession(s), '', busy || hasMove(s),
              hasMove(s) ? 'Move to background before closing from Simmer' : 'Stop the process and keep the conversation available to reopen')}
        </>
      )}
    </div>
  )
}
