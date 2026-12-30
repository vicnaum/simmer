import { useState, useEffect, useRef } from 'react'
import { useStore } from './store'
import { Menu, useClock } from './common'
import type { Meter } from './types'
import { closeNew, open } from './controls'
import { accountsOf, providerOf } from './format'
import { claudeModels } from './Settings'
import { agentName, agentsOf, defaultAgent } from './newDefaults'
import { failure, post, report, notice, Rejection, type ResponseInfo } from './actions'
const perms = {
  claude: [
    ['default', 'ask'],
    ['acceptEdits', 'accept edits'],
    ['plan', 'plan mode'],
    ['bypassPermissions', 'Skip permission questions'],
  ],
  codex: [
    ['default', 'workspace write (ask for approval)'],
    ['plan', 'read-only sandbox'],
    ['bypassPermissions', 'full access (skip approvals)'],
  ],
}
function allowance(meter: Meter | null | undefined, now: number) {
  const values = []
  if (meter?.five_hour != null && (!meter.five_resets || meter.five_resets > now))
    values.push(Math.round(meter.five_hour) + '% of 5 hours')
  if (meter?.week != null && (!meter.resets || meter.resets > now))
    values.push(Math.round(meter.week) + '% of week')
  return values.join(' · ') || 'No usage data yet'
}

// What was typed outlives closing the form by mistake, until a session starts with it.
let draft = { name: '', prompt: '' }

type Started = ResponseInfo & { job?: string; first_turn?: { status: string }; created_folder?: string }
/** A choice other than the default one can become the default right here. */
function MakeDefault({ agent }: { agent: string }) {
  const current = useStore((st) => defaultAgent(st.data))
  const several = useStore((st) => agentsOf(st.data?.usage).length > 2)
  const [error, fail] = useState('')
  if (agent === current) return null
  return (
    <span className="small">
      <button type="button" className="link" data-tip="New sessions start on this from now on"
        onClick={() => { fail(''); post('new-defaults', { agent }).catch((e) => fail(failure(e))) }}>
        Always start on {agentName(agent, several)}
      </button>
      {error && <span className="new-error"> {error}</span>}
    </span>
  )
}

export function New({ folder, quick: short = false }: { folder: string; quick?: boolean }) {
  // "More options" turns the quick form into the full one.
  const [quick, shorten] = useState(short)
  const usualAgent = useStore((st) => defaultAgent(st.data))
  const usage = useStore((st) => st.data?.usage)
  const now = useClock(30000)
  const accounts = accountsOf(usage).join('')
  const others = accounts.slice(1)
  const [account, choose] = useState(usualAgent === 'codex' ? 'a' : usualAgent)
  const [permission, setPermission] = useState('')
  const [attempt, retry] = useState(0)
  // Why a further account can't be used, null when it can.
  const [reasons, disable] = useState<Record<string, string | null>>({})
  const unavailable = (id: string) =>
    id === 'a' ? null : !others.includes(id) ? "Not configured in Simmer's settings." : id in reasons ? reasons[id] : 'Checking login…'
  useEffect(() => {
    let active = true
    disable({})
    for (const id of others) {
      const answer = (reason: string | null) => { if (active) disable((old) => ({ ...old, [id]: reason })) }
      post<{ reason: string | null }>('account-status', { account: id }).then(
        (status) => answer(status.reason), () => answer('Could not check the Claude ' + id.toUpperCase() + ' login.'))
    }
    return () => { active = false }
  }, [others, attempt])
  const folders = useStore((st) => st.data?.order)
  const models = useStore((st) => st.data?.codex_models)
  const usual = useStore((st) => st.data?.new_session_permission)
  const [cli, agent] = useState<'codex' | 'claude'>(usualAgent === 'codex' ? 'codex' : 'claude'),
    [model, pick] = useState('')
  const [missing, offer] = useState(false),
    [busy, set] = useState(false),
    [msg, note] = useState(''),
    [result, started] = useState<Started>()
  const [error, failed] = useState(false),
    [trust, ask] = useState<ResponseInfo['trust']>()
  const lock = useRef(false)
  const [checking, check] = useState<{ before: Set<string>; cwd: string; name: string }>()
  useEffect(() => {
    if (!checking && !result) return
    function inspect() {
      if (!checking) return
      const candidates = Object.values(useStore.getState().data?.sessions || {}).filter(
        (r) =>
          r.cwd === checking.cwd &&
          r.cli === cli &&
          (cli !== 'claude' || (r.account || 'a') === account) &&
          !checking.before.has(r.sid) &&
          (!checking.name || r.title === checking.name || r.name === checking.name),
      )
      if (candidates.length === 1)
        note('A new session appeared: ' + candidates[0].title + '. Check the list before trying again.')
    }
    inspect()
    const unsubscribe = useStore.subscribe((st, last) => {
      if (st.data !== last.data) inspect()
    })
    const timer = setTimeout(() => {
      note(
        checking
          ? 'It may have started, check the list before trying again.'
          : 'Session started. Check the list for the new session.',
      )
      if (checking) {
        check(undefined)
        set(false)
        lock.current = false
      }
    }, 15000)
    return () => {
      unsubscribe()
      clearTimeout(timer)
    }
  }, [checking, result, cli, account])
  const available =
    cli === 'codex' &&
    (models?.find((m) => m.id === model) || models?.find((m) => m.isDefault))?.daybreakAvailability
  const found = useStore(
    (st) =>
      result &&
      Object.values(st.data?.sessions || {}).find(
        (s) => s.cli === cli && (cli !== 'claude' || (s.account || 'a') === account) &&
          (result.sid ? s.sid === result.sid : !!result.job && s.job === result.job),
      ),
  )
  useEffect(() => {
    if (found) open(found, true)
  }, [found])
  // Not while the login is still being checked: the server checks it again before it starts anything.
  const blocked = cli === 'claude' && account !== 'a' && (!others.includes(account) || !!reasons[account])
  // While it starts, the answer has to arrive here.
  const closable = !busy || !!result
  useEffect(() => {
    if (!closable) return
    const escape = (event: KeyboardEvent) => {
      const target = event.target as Element
      if (event.key !== 'Escape' || event.repeat || event.isComposing || event.defaultPrevented ||
        useStore.getState().drawer || document.querySelector('dialog[open],#lightbox,#ctxmenu') ||
        (target !== document.body && !target.closest?.('#main')))
        return
      event.preventDefault()
      closeNew()
    }
    document.addEventListener('keydown', escape)
    return () => document.removeEventListener('keydown', escape)
  }, [closable])
  function resetOffer() {
    ask(undefined)
    offer(false)
    note('')
  }
  // Read FormData before locking the form, since disabled fields are omitted.
  async function submit(data: FormData) {
    if (lock.current || blocked) return
    const value = (key: string) => String(data.get(key) || '')
    const cwd = value('cwd').trim()
    const before = new Set(Object.values(useStore.getState().data?.sessions || {}).map((r) => r.sid))
    lock.current = true
    set(true)
    failed(false)
    note(missing ? 'Creating folder and starting…' : 'Starting session…')
    try {
      const r = await post<Started>('new', {
        cwd,
        cli,
        ...(cli === 'claude' ? { account } : {}),
        model,
        perm: value('perm'),
        prompt: value('prompt'),
        name: value('name').trim(),
        daybreak: available === 'available' && data.has('daybreak'),
        ...(missing || quick ? { create_folder: true } : {}),
      })
      started(r)
      draft = { name: '', prompt: '' }
      note((r.created_folder ? 'Created folder ' + r.created_folder + '. ' : '') + 'Session started.')
      if (r.sid) {
        const state = r.first_turn?.status
        report(r.sid, r)
        if (state === 'rejected' || state === 'unknown')
          notice(
            r.sid,
            state === 'rejected'
              ? 'Session started. Codex rejected the first message.'
              : 'Session started. Check the transcript for the first message before sending again.',
          )
      }
    } catch (e) {
      const missingFolder = e instanceof Rejection && e.body.code === 'folder_missing'
      if (e instanceof Rejection) {
        ask(e.body.trust)
        if (cli === 'claude' && account !== 'a' && !e.body.trust) retry((n) => n + 1)
      }
      offer(missingFolder)
      failed(!missingFolder && !(e instanceof Rejection && e.body.trust))
      note(missingFolder ? 'New folder: ' + cwd + ' will be created when you start.' : failure(e))
      if (e instanceof Rejection) {
        set(false)
        lock.current = false
      } else check({ before, cwd, name: value('name').trim() })
    }
  }
  return (
    <div className="overview">
      <Menu />
      <h2 style={{ margin: '0 0 14px' }}>{quick ? 'Quick session' : 'New background session'}</h2>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          void submit(new FormData(e.currentTarget))
        }}
      >
        <fieldset id="new-fields" className="new-fields" disabled={busy}>
          {quick && (
            <>
              <input type="hidden" name="cwd" value={folder} />
              <input type="hidden" name="perm" value={permission || (cli === 'claude' ? usual || 'default' : 'default')} />
              <textarea id="new-prompt" name="prompt" rows={4} autoFocus defaultValue={draft.prompt} aria-label="Message"
                placeholder="What do you need? (Enter to start, Shift+Enter for a new line)" style={{ width: '100%' }}
                onChange={(e) => { draft.prompt = e.target.value }}
                onKeyDown={(e) => {
                  if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing) return
                  e.preventDefault()
                  e.currentTarget.form?.requestSubmit()
                }} />
              <fieldset className="account-choice">
                {agentsOf(usage).map((id) => {
                  const why = id === 'codex' ? null : unavailable(id)
                  return (
                    <label key={id}>
                      <input type="radio" name="agent" value={id} checked={(cli === 'codex' ? 'codex' : account) === id}
                        disabled={!!why} onChange={() => {
                          resetOffer(); setPermission(''); pick('')
                          agent(id === 'codex' ? 'codex' : 'claude')
                          if (id !== 'codex') choose(id)
                        }} />
                      <strong>{agentName(id, !!others)}</strong>
                      <span>{why || allowance(usage?.[id === 'codex' ? 'codex' : providerOf(id)], now)}</span>
                    </label>
                  )
                })}
              </fieldset>
              <span className="small">
                In {folder}.{' '}
                <button type="button" className="link" onClick={() => shorten(false)}>More options</button>
              </span>
            </>
          )}
          {!quick && <>
          <label>
            Folder
            <br />
            <input
              id="new-cwd"
              name="cwd"
              type="text"
              style={{ width: '100%' }}
              list="new-folders"
              defaultValue={folder}
              onChange={resetOffer}
            />
          </label>
          <datalist id="new-folders">
            {folders?.map((f) => (
              <option key={f} value={f} />
            ))}
          </datalist>
          <label>
            Name (optional)
            <br />
            <input id="new-name" type="text" name="name" defaultValue={draft.name} onChange={(e) => { draft.name = e.target.value }} style={{ width: '100%' }} />
          </label>
          <label>
            First message (optional)
            <br />
            <textarea id="new-prompt" name="prompt" rows={5} defaultValue={draft.prompt} onChange={(e) => { draft.prompt = e.target.value }} style={{ width: '100%' }} />
          </label>
          {cli === 'claude' && others && (
            <fieldset className="account-choice">
              <legend>Claude account</legend>
              {accounts.split('').map((id) => {
                const why = unavailable(id)
                return (
                  <label key={id}>
                    <input type="radio" name="account" value={id} checked={account === id}
                      disabled={!!why} onChange={() => { resetOffer(); choose(id) }} />
                    <strong>{id.toUpperCase()}</strong>
                    <span>{why || allowance(usage?.[providerOf(id)], now)}</span>
                  </label>
                )
              })}
              {others.split('').some((id) => reasons[id]) && (
                <button type="button" onClick={() => retry((n) => n + 1)}>Check again</button>
              )}
            </fieldset>
          )}
          <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap' }}>
            <label>
              Agent
              <br />
              <select
                id="new-cli"
                data-tip="Choose which agent handles the new conversation"
                value={cli}
                onChange={(e) => {
                  resetOffer()
                  setPermission('')
                  agent(e.target.value === 'claude' ? 'claude' : 'codex')
                  pick('')
                }}
              >
                <option value="claude">Claude Code</option>
                <option value="codex">Codex</option>
              </select>
            </label>
            <label>
              Permissions
              <br />
              <select value={permission || (cli === 'claude' ? usual || 'default' : 'default')}
                onChange={(e) => setPermission(e.target.value)} name="perm" id="new-perm" data-tip="Choose when the agent can act without asking for approval">
                {perms[cli].map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Model
              <br />
              <select id="new-model" data-tip="Choose the model for the first turn" value={model} onChange={(e) => pick(e.target.value)}>
                <option value="">default</option>
                {cli === 'claude'
                  ? claudeModels.map(([id]) => <option key={id}>{id}</option>)
                  : models?.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.displayName}
                      </option>
                    ))}
              </select>
            </label>
            {(available === 'available' || available === 'enrollmentRequired') && (
              <label key={available}>
                <br />
                <input type="checkbox" name="daybreak" data-tip="Use Daybreak for turns in the new Codex session" disabled={available !== 'available'} /> Daybreak{' '}
                {available === 'enrollmentRequired' ? ' enrollment required' : ''}
              </label>
            )}
          </div>
          </>}
          <MakeDefault agent={cli === 'codex' ? 'codex' : account} />
        </fieldset>
          <div className="new-actions">
            <button disabled={blocked || busy} className="primary" data-tip={missing ? 'Create this folder before starting the conversation' : 'Start with the selected folder, provider, and settings'} id={missing ? 'new-create' : 'new-start'}>
              {missing && !quick ? 'Create folder and start' : quick ? 'Start' : 'Start session'}
            </button>
            <button type="button" id="new-cancel" disabled={!closable} onClick={closeNew} data-tip="Back to where you were (Esc). What you typed is kept">
              {result ? 'Close' : 'Cancel'}
            </button>
            <span id="new-msg" className={'small ' + (error ? 'new-error' : '')} role="status">
              {msg}
            </span>
          </div>
          {trust && !blocked && (
            <button
              type="button"
              disabled={busy}
              id="new-trust"
              data-tip={'Let Claude work in ' + trust.cwd + ', then start the session'}
              onClick={async (event) => {
                const data = new FormData(event.currentTarget.form!)
                set(true)
                note('Trusting the folder…')
                try {
                  await post('trust-workspace', trust)
                } catch (e) {
                  failed(true)
                  note(failure(e))
                  return
                } finally {
                  set(false)
                }
                ask(undefined)
                void submit(data)
              }}
            >
              Trust this folder and start
            </button>
          )}
      </form>
    </div>
  )
}
