import { useCallback, useEffect, useState } from 'react'
import { useStore } from './store'
import { Menu } from './common'
import { get } from './stream'
import { failure, post } from './actions'
import { shellPath } from './format'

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

function Command({ text }: { text: string }) {
  const [copied, set] = useState(false)
  useEffect(() => {
    if (!copied) return
    const id = setTimeout(() => set(false), 1500)
    return () => clearTimeout(id)
  }, [copied])
  return (
    <span className="setup-command">
      <code>{text}</code>
      <button
        type="button"
        data-tip="Copy this command, then run it in Terminal"
        onClick={() => void navigator.clipboard.writeText(text).then(() => set(true))}
      >
        {copied ? 'Copied' : 'Copy'}
      </button>
    </span>
  )
}

type SecondStatus = {
  folder: string | null
  home?: string
  shared?: boolean
  logged_in?: boolean
  problem?: string | null
  error?: string
  own_settings?: boolean
}

/** An optional second Claude login (for example work and personal), in a Claude folder of its own. */
export function SecondAccount() {
  const [status, set] = useState<SecondStatus>()
  const [folder, type] = useState('')
  const [busy, work] = useState(false)
  const [error, fail] = useState('')
  const load = useCallback(async (retry = false) => {
    work(true)
    fail('')
    try {
      // Check again also retries what an open session of the account held up (turning Remote Control off).
      const next = retry
        ? await post<SecondStatus>('second-account', { check: true })
        : await get<SecondStatus>('/api/second-account')
      set(next)
      type((old) => old || next.folder || '')
    } catch (e) {
      fail(failure(e))
    } finally {
      work(false)
    }
  }, [])
  useEffect(() => void load(), [load])
  async function use(value: string) {
    work(true)
    fail('')
    try {
      const next = await post<SecondStatus>('second-account', { folder: value })
      set(next)
      type(next.folder || '')
      useStore.setState({})
    } catch (e) {
      fail(failure(e))
    } finally {
      work(false)
    }
  }
  const home = status?.home || status?.folder || folder || '<folder>'
  const changed = folder.trim() !== (status?.folder || '')
  return (
    <>
      <h3>Second Claude account</h3>
      <p className="small">
        Optional: a second Claude subscription next to your usual one, for example for work. It keeps its login in a
        folder of its own. New sessions then let you choose the account, the sidebar shows both accounts’ plan usage,
        and a session can continue on the other account. A new, empty folder shares your conversations with the first
        account; a folder that already has its own sessions is used as it is. A folder without its own settings.json
        follows your first account’s settings; one with its own keeps them. Either way Simmer turns Remote Control and
        Claude’s non-essential network traffic off for this account.
      </p>
      <div className="setup-second">
        <input
          type="text"
          value={folder}
          placeholder="~/.claude-work"
          aria-label="Folder for the second Claude account"
          onChange={(e) => type(e.target.value)}
        />
        <button
          type="button"
          disabled={busy || !folder.trim() || !changed}
          data-tip="Use this folder for the second Claude account (made if it doesn’t exist)"
          onClick={() => void use(folder)}
        >
          {busy && changed ? 'Saving…' : 'Use this folder'}
        </button>
        {status?.folder && (
          <button
            type="button"
            disabled={busy}
            data-tip="Stop using a second account. Its folder and login stay where they are."
            onClick={() => void use('')}
          >
            Remove
          </button>
        )}
      </div>
      {status?.folder && (
        <div className="setup-tool">
          <span className={'setup-mark' + (status.logged_in && !status.problem ? ' ok' : '')} aria-hidden="true">
            {busy ? '…' : status.logged_in && !status.problem ? '✓' : '–'}
          </span>
          <div>
            <b>Claude B</b>{' '}
            <span className="small">
              {busy
                ? 'Checking…'
                : status.error || (status.logged_in ? status.problem || 'ready' : 'not logged in')}
              {!busy && !status.error && (status.shared ? ' · shares conversations with your first account'
                : ' · keeps its own conversations')}
              {!busy && !status.error && (status.own_settings ? ' · keeps its own settings' : ' · settings follow your first account')}
            </span>
            {!busy && !status.error && !status.logged_in && (
              <div className="setup-fix">
                <span className="small">Log in with the second account: run in Terminal, then Check again:</span>
                <Command text={'CLAUDE_CONFIG_DIR=' + shellPath(home) + ' claude auth login'} />
              </div>
            )}
          </div>
        </div>
      )}
      {status?.folder && (
        <div className="setup-check">
          <button type="button" disabled={busy} data-tip="Check the second account’s login again" onClick={() => void load(true)}>
            {busy ? 'Checking…' : 'Check again'}
          </button>
        </div>
      )}
      {error && <div className="new-error">{error}</div>}
    </>
  )
}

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
              {tool && !ok && (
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
      {!first && <SlimSetting />}
      {!first && <SecondAccount />}
    </div>
  )
}
const atStart = document.querySelector<HTMLMetaElement>('meta[name=sess-setup]')?.content === 'needed'
let finished = false
/** The page itself says so at first, because the session list comes later. */
export const useNeedsSetup = () =>
  useStore((s) => !finished && (s.data ? s.data.setup_done === false : atStart))
