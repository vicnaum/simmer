import { useCallback, useEffect, useState } from 'react'
import { useStore } from './store'
import { Menu } from './common'
import { get } from './stream'
import { failure, post } from './actions'
import { Accounts, Command, Login } from './Accounts'
import { agentName, agentsOf, defaultAgent } from './newDefaults'

type Tool = { found: boolean; version?: string; logged_in?: boolean }
type Status = {
  claude: Tool
  codex: Tool
  packaged: boolean
  new_session_permission: string
  helpers: boolean
  keep_warm: string
  start_codex: boolean
  setup_done: boolean
}
const tools = [
  {
    key: 'claude',
    name: 'Claude Code',
    install: 'curl -fsSL https://claude.ai/install.sh | bash',
    login: 'claude auth login',
    help: 'https://code.claude.com/docs/en/setup',
  },
  {
    key: 'codex',
    name: 'Codex',
    install: 'npm install -g @openai/codex',
    login: 'codex login',
    help: 'https://developers.openai.com/codex/cli',
  },
] as const

/** Live switch: agent sessions slim themselves when their context is nearly full. */
export function SlimSetting() {
  const on = useStore((st) => st.data?.auto_slim !== false)
  const [busy, work] = useState(false)
  const [error, fail] = useState('')
  return (
    <>
      <h3>Slimming</h3>
      <label className="setup-choice">
        <input
          type="checkbox"
          checked={on}
          disabled={busy}
          onChange={(e) => {
            const agents = e.target.checked
            work(true)
            fail('')
            post('auto-slim', { agents })
              .catch((e) => fail(failure(e)))
              .finally(() => work(false))
          }}
        />
        <span>
          Agent sessions slim themselves at 90% full
          <span className="small">
            A worker, or a session only agents write to, gets a slim queued when its context reaches 90% of the window.
            It runs at its next idle moment. Sessions you talk to get a card at 85% asking whether to slim.
          </span>
        </span>
      </label>
      {error && <div className="new-error">{error}</div>}
    </>
  )
}

/** Live: what new sessions start on, and where quick ones live. */
export function NewDefaults() {
  const usage = useStore((st) => st.data?.usage)
  const agent = useStore((st) => defaultAgent(st.data))
  const saved = useStore((st) => st.data?.quick_folder || '~/Simmer')
  const [folder, type] = useState<string>()
  const [busy, work] = useState(false)
  const [error, fail] = useState('')
  const agents = agentsOf(usage)
  function change(body: { agent?: string; folder?: string }) {
    work(true)
    fail('')
    post('new-defaults', body).then(() => { if (body.folder) type(undefined) }, (e) => fail(failure(e))).finally(() => work(false))
  }
  return (
    <>
      <h3>Starting sessions</h3>
      <label className="setup-field">
        New sessions start on{' '}
        <select value={agent} disabled={busy} onChange={(e) => change({ agent: e.target.value })}>
          {agents.map((id) => <option key={id} value={id}>{agentName(id, agents.length > 2)}</option>)}
        </select>
        <span className="small">You can still choose another one for each session.</span>
      </label>
      <form className="setup-field" onSubmit={(e) => { e.preventDefault(); change({ folder: folder ?? saved }) }}>
        <label>
          Folder for quick sessions (⚡){' '}
          <input type="text" value={folder ?? saved} onChange={(e) => type(e.target.value)} />
        </label>{' '}
        <button disabled={busy || folder === undefined || folder.trim() === saved}>Change</button>
        <span className="small">For small things that belong to no project. Simmer creates it if needed.</span>
      </form>
      {error && <div className="new-error">{error}</div>}
    </>
  )
}

export function Setup() {
  const [status, set] = useState<Status>()
  const [permission, choose] = useState('')
  const [helpers, allow] = useState(true)
  const [warmWaiting, warm] = useState(false)
  const [startCodex, start] = useState(true)
  const [checking, check] = useState(false)
  const [saving, save] = useState(false)
  const [error, fail] = useState('')
  const load = useCallback(async () => {
    check(true)
    fail('')
    try {
      const next = await get<Status>('/api/setup')
      set((old) => {
        // Checking again must not undo choices already made on the page.
        if (!old) {
          choose(next.new_session_permission)
          allow(next.setup_done ? next.helpers : true)
          warm(next.keep_warm === 'auto')
          start(next.start_codex)
        }
        return next
      })
    } catch (e) {
      fail('Couldn’t check this Mac: ' + (e as Error).message)
    } finally {
      check(false)
    }
  }, [])
  useEffect(() => void load(), [load])
  const first = !status?.setup_done
  const ready = status && tools.some(({ key }) => status[key].found && status[key].logged_in)
  async function submit() {
    save(true)
    fail('')
    try {
      await post('setup', {
        new_session_permission: permission,
        helpers,
        keep_warm: warmWaiting ? 'auto' : 'chosen',
        start_codex: startCodex,
      })
      finished = true
      location.hash = ''
      useStore.setState({})
    } catch (e) {
      fail(failure(e))
    } finally {
      save(false)
    }
  }
  return (
    <div className="overview setup">
      <Menu />
      <h2>{first ? 'Welcome to Simmer' : 'Settings'}</h2>
      {first && (
        <p>
          Simmer shows all your Claude Code and Codex sessions in one place and keeps them running in the background.
          Simmer runs only on this Mac.
        </p>
      )}
      <h3>Your agents</h3>
      {tools.map(({ key, name, install, login, help }) => {
        const tool = status?.[key]
        const ok = tool?.found && tool.logged_in
        return (
          <div className="setup-tool" key={key}>
            <span className={'setup-mark' + (ok ? ' ok' : '')} aria-hidden="true">
              {!tool ? '…' : ok ? '✓' : '–'}
            </span>
            <div>
              <b>{name}</b>{' '}
              <span className="small">
                {!tool ? 'Checking…' : ok ? 'ready · ' + tool.version : tool.found ? 'not logged in' : 'not installed'}
              </span>
              {tool?.found && !ok && key === 'claude' && <Login account="a" command={login} done={load} />}
              {tool && !ok && !(tool.found && key === 'claude') && (
                <div className="setup-fix">
                  <span className="small">
                    Run in Terminal, or{' '}
                    <a href={help} target="_blank" rel="noreferrer">
                      read how
                    </a>
                    :
                  </span>
                  <Command text={tool.found ? login : install} />
                </div>
              )}
            </div>
          </div>
        )
      })}
      <div className="setup-check">
        <button type="button" disabled={checking} data-tip="Look for Claude Code and Codex again" onClick={load}>
          {checking ? 'Checking…' : 'Check again'}
        </button>
        {status && !ready && <span className="small">You need at least one of them.</span>}
      </div>

      <h3>New Claude sessions</h3>
      {[
        ['default', 'Ask me before changing files or running commands', 'Questions appear in Simmer as cards. Recommended.'],
        ['bypassPermissions', 'Never ask', 'Claude can change and delete anything you can. Only for work you can undo.'],
      ].map(([value, label, hint]) => (
        <label className="setup-choice" key={value}>
          <input
            type="radio"
            name="permission"
            checked={permission === value || (value === 'default' && !!permission && permission !== 'bypassPermissions')}
            onChange={() => choose(value)}
          />
          <span>
            {label}
            <span className="small">{hint}</span>
          </span>
        </label>
      ))}

      {status?.packaged && (
        <>
          <h3>Teamwork</h3>
          <label className="setup-choice">
            <input type="checkbox" checked={helpers} onChange={(e) => allow(e.target.checked)} />
            <span>
              Let sessions start workers and message each other
              <span className="small">
                Adds the agent-chat command and three skills for Claude and Codex. Skills you already have stay as they
                are.
              </span>
            </span>
          </label>
        </>
      )}
      {!first && (
        <>
          <h3>In the background</h3>
          <label className="setup-choice">
            <input type="checkbox" checked={warmWaiting} onChange={(e) => warm(e.target.checked)} />
            <span>
              Also keep sessions warm that seem to wait for something
              <span className="small">
                A background command, a worker or an answer from another session. Each ping uses a little of your limit.
                Sessions you keep warm yourself with the pot are always kept warm.
              </span>
            </span>
          </label>
          {status?.packaged && status.codex.found && (
            <label className="setup-choice">
              <input type="checkbox" checked={startCodex} onChange={(e) => start(e.target.checked)} />
              <span>
                Start Codex’s background process at login
                <span className="small">Codex sessions run in it. A change here counts from the next login.</span>
              </span>
            </label>
          )}
        </>
      )}
      <div className="setup-check">
        <button
          type="button"
          className="primary"
          data-tip={first ? 'Save and show your sessions' : 'Save these settings'}
          disabled={saving || !status || (first && !ready)}
          onClick={submit}
        >
          {saving ? 'Saving…' : first ? 'Start using Simmer' : 'Save'}
        </button>
        {error && <span className="new-error">{error}</span>}
      </div>
      {!first && <NewDefaults />}
      {!first && <SlimSetting />}
      {!first && <Accounts />}
    </div>
  )
}
const atStart = document.querySelector<HTMLMetaElement>('meta[name=sess-setup]')?.content === 'needed'
let finished = false
/** The page itself says so at first, because the session list comes later. */
export const useNeedsSetup = () =>
  useStore((s) => !finished && (s.data ? s.data.setup_done === false : atStart))
