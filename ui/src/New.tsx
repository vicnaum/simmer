import { useState, useEffect, useRef } from 'react'
import { useStore } from './store'
import { Menu } from './common'
import { open } from './controls'
import { claudeModels } from './Settings'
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
type Started = ResponseInfo & { job?: string; first_turn?: { status: string }; created_folder?: string }
export function New({ folder }: { folder: string }) {
  const folders = useStore((st) => st.data?.order)
  const models = useStore((st) => st.data?.codex_models)
  const usual = useStore((st) => st.data?.new_session_permission)
  const [cli, agent] = useState<'codex' | 'claude'>('claude'),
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
  }, [checking, result, cli])
  const available =
    cli === 'codex' &&
    (models?.find((m) => m.id === model) || models?.find((m) => m.isDefault))?.daybreakAvailability
  const found = useStore(
    (st) =>
      result &&
      Object.values(st.data?.sessions || {}).find(
        (s) => (result.sid && s.sid === result.sid) || (result.job && s.job === result.job),
      ),
  )
  useEffect(() => {
    if (found) open(found, true)
  }, [found])
  async function submit(form: HTMLFormElement) {
    if (lock.current) return
    const data = new FormData(form)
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
        model,
        perm: value('perm'),
        prompt: value('prompt'),
        name: value('name').trim(),
        daybreak: available === 'available' && data.has('daybreak'),
        ...(missing ? { create_folder: true } : {}),
      })
      started(r)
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
      if (e instanceof Rejection) ask(e.body.trust)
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
      <h2 style={{ margin: '0 0 14px' }}>New background session</h2>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          void submit(e.currentTarget)
        }}
      >
        <fieldset id="new-fields" className="new-fields" disabled={busy}>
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
              onChange={() => {
                ask(undefined)
                offer(false)
                note('')
              }}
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
            <input id="new-name" type="text" name="name" style={{ width: '100%' }} />
          </label>
          <label>
            First message (optional)
            <br />
            <textarea id="new-prompt" name="prompt" rows={5} style={{ width: '100%' }} />
          </label>
          <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap' }}>
            <label>
              Agent
              <br />
              <select
                id="new-cli"
                data-tip="Choose which agent handles the new conversation"
                value={cli}
                onChange={(e) => {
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
              <select key={cli + usual} defaultValue={cli === 'claude' ? usual : undefined} name="perm" id="new-perm" data-tip="Choose when the agent can act without asking for approval">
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
          <div className="new-actions">
            <button className="primary" data-tip={missing ? 'Create this folder before starting the conversation' : 'Start with the selected folder, provider, and settings'} id={missing ? 'new-create' : 'new-start'}>
              {missing ? 'Create folder and start' : 'Start session'}
            </button>
            <span id="new-msg" className={'small ' + (error ? 'new-error' : '')} role="status">
              {msg}
            </span>
          </div>
          {trust && (
            <button
              type="button"
              id="new-trust"
              data-tip={'Let Claude work in ' + trust.cwd + ', then start the session'}
              onClick={async (event) => {
                const form = event.currentTarget.form!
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
                // Read the form only after its fields are enabled again.
                requestAnimationFrame(() => void submit(form))
              }}
            >
              Trust this folder and start
            </button>
          )}
        </fieldset>
      </form>
    </div>
  )
}
