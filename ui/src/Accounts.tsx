import { useCallback, useEffect, useRef, useState } from 'react'
import { useStore } from './store'
import { get } from './stream'
import { failure, post } from './actions'
import { providerName, providerOf, shellPath } from './format'

type Plan = { name: string; price: number }
export type Account = {
  account: string
  home: string
  logged_in: boolean
  expired: boolean
  email?: string | null
  /** what Claude reports, and the monthly price the user entered instead */
  plan: Plan | null
  price: number | null
  /** Anthropic's security program: what counts, and what Claude's own model list shows */
  security?: { member: boolean; detected: boolean }
  same_as: string | null
  problem: string | null
  shared?: boolean
  own_settings?: boolean
  stamp: string
}
type Overview = { accounts: Account[]; error?: string; next: { account: string; folder: string } | null }

const PLANS: Plan[] = [{ name: 'Pro', price: 20 }, { name: 'Max', price: 100 }, { name: 'Ultra', price: 200 }]
export const planText = (plan: Plan) => `${plan.name}, $${plan.price} a month`

export function Command({ text }: { text: string }) {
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

const EVERY = 3000, GIVE_UP = 10 * 60_000
/** Asks for the account's card until its login is another one than before. After 10 minutes it stops. Returns a cancel. */
export function watchLogin(before: string, ask: () => Promise<Account | null>, done: (card: Account) => void, late: () => void) {
  const end = Date.now() + GIVE_UP
  let live = true
  let timer = setTimeout(look, EVERY)
  async function look() {
    const card = await ask().catch(() => null)
    if (!live) return
    if (card?.logged_in && card.stamp !== before) done(card)
    else if (Date.now() >= end) late()
    else timer = setTimeout(look, EVERY)
  }
  return () => {
    live = false
    clearTimeout(timer)
  }
}

/** Opens the user's terminal with Claude's own login, and waits until Claude reports it. Simmer sees no code or password. */
export function Login({ account, command, label = 'Log in', done }: {
  account: string
  command: string
  label?: string
  done: (card: Account) => void
}) {
  const [waiting, wait] = useState('')
  const [error, fail] = useState('')
  const finish = useRef(done)
  finish.current = done
  useEffect(() => {
    if (!waiting) return
    return watchLogin(waiting, () => post<Account>('accounts', { action: 'status', account }), (card) => {
      wait('')
      finish.current(card)
    }, () => {
      wait('')
      fail('No login after 10 minutes. Try again.')
    })
  }, [waiting, account])
  async function start() {
    fail('')
    try {
      const before = await post<Account>('accounts', { action: 'status', account })
      await post('accounts', { action: 'login', account })
      wait(before.stamp)
    } catch (e) {
      fail(failure(e))
    }
  }
  if (waiting)
    return (
      <div className="setup-fix" role="status">
        <span className="small">
          <span className="control-spinner" /> Finish signing in in your browser. If it opens with the wrong account, copy
          the link from the terminal window into a private window. If Claude asks for a code, paste it in the terminal.
        </span>{' '}
        <button type="button" data-tip="Stop waiting. Close the terminal window yourself." onClick={() => wait('')}>Cancel</button>
      </div>
    )
  return (
    <div className="setup-fix">
      <button type="button" data-tip="Opens a terminal window with Claude’s own login" onClick={() => void start()}>{label}</button>
      {error && (
        <>
          <div className="new-error">{error}</div>
          <span className="small">Or run this in Terminal, then Check again:</span>
          <Command text={command} />
        </>
      )}
    </div>
  )
}

export const loginCommand = (card: Pick<Account, 'account' | 'home'>) =>
  (card.account === 'a' ? '' : 'CLAUDE_CONFIG_DIR=' + shellPath(card.home) + ' ') + 'claude auth login'

function PlanChoice({ card, choose }: { card: Account; choose: (price: number | null) => void }) {
  const [other, type] = useState<string>()
  const known = PLANS.find((p) => p.price === card.price)
  const value = other != null ? 'other' : card.price == null ? '' : known ? String(card.price) : 'other'
  return (
    <div className="account-plan">
      <label className="small">
        Plan{' '}
        <select
          value={value}
          data-tip="What this account costs you. Simmer shows prices at this plan’s value."
          onChange={(e) => {
            if (e.target.value === 'other') return type(String(card.price ?? card.plan?.price ?? ''))
            type(undefined)
            choose(e.target.value ? Number(e.target.value) : null)
          }}
        >
          <option value="">{card.plan ? planText(card.plan) + ' (as Claude reports it)' : 'As Claude reports it (no known price)'}</option>
          {PLANS.map((p) => <option key={p.name} value={p.price}>{planText(p)}</option>)}
          <option value="other">{card.price != null && !known ? `$${card.price} a month` : 'Another price…'}</option>
        </select>
      </label>
      {other != null && (
        <form onSubmit={(e) => { e.preventDefault(); choose(Number(other)); type(undefined) }}>
          $ <input type="number" min={1} max={10000} step="any" required autoFocus value={other} aria-label="Dollars a month"
            onChange={(e) => type(e.target.value)} /> a month <button type="submit">Set price</button>
        </form>
      )}
    </div>
  )
}

export function AccountCard({ card, busy, act }: {
  card: Account
  busy: boolean
  act: (body: Record<string, unknown>, account: string) => void
}) {
  const meter = useStore((st) => st.data?.usage?.[providerOf(card.account)])
  const further = card.account !== 'a'
  const ok = card.logged_in && !card.problem && !card.expired
  const state = !card.logged_in ? card.problem && !/^Not logged in/.test(card.problem) ? card.problem : 'not logged in'
    : card.expired ? 'the login has expired' : card.problem || 'ready'
  return (
    <div className="setup-tool">
      <span className={'setup-mark' + (ok ? ' ok' : '')} aria-hidden="true">{busy ? '…' : ok ? '✓' : '–'}</span>
      <div>
        <b>{providerName(providerOf(card.account))}</b>{' '}
        <span className="small">{[card.email, state].filter(Boolean).join(' · ')}</span>
        {further && (
          <div className="small">
            {card.home}
            {card.shared ? ' · shares conversations with your first account' : ' · keeps its own conversations'}
            {card.own_settings ? ' · keeps its own settings' : ' · settings follow your first account'}
          </div>
        )}
        {(!card.logged_in || card.expired || card.same_as) && (
          <Login account={card.account} command={loginCommand(card)} label={card.logged_in ? 'Log in again' : 'Log in'}
            done={() => act({ action: 'usage' }, card.account)} />
        )}
        {card.logged_in && <PlanChoice card={card} choose={(price) => act({ action: 'plan', price }, card.account)} />}
        {card.logged_in && card.security && (
          <label className="small account-security"
            data-tip="Anthropic’s Cyber Verification Program. Approval counts for one account only: elsewhere Claude can flag legitimate security work and move the session to a weaker model.">
            <input type="checkbox" checked={card.security.member} disabled={busy}
              onChange={(e) => act({ action: 'security', member: e.target.checked }, card.account)} />{' '}
            In Anthropic’s security program
            {card.security.member === card.security.detected
              ? card.security.detected ? ' (detected)' : ''
              : card.security.detected ? ' (detected, but you turned it off)' : ' (set by you)'}
          </label>
        )}
        <div className="account-actions">
          {ok && meter?.week == null && (
            <button type="button" disabled={busy} onClick={() => act({ action: 'usage' }, card.account)}
              data-tip="Asks Claude one very short question to see this account’s limits. It uses a little of them.">
              Read usage
            </button>
          )}
          {further && (
            <button type="button" disabled={busy} onClick={() => act({ action: 'check' }, card.account)}
              data-tip="Checks the login and asks Claude one very short question. It uses a little of this account’s limit.">
              {busy ? 'Checking…' : 'Check again'}
            </button>
          )}
          {further && (
            <button type="button" disabled={busy} onClick={() => act({ action: 'remove' }, card.account)}
              data-tip="Stop using this account in Simmer. Its folder and login stay where they are.">
              Remove
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

/** Every Claude login Simmer uses: the usual one, and further ones (for example work and personal) in folders of their own. */
export function Accounts() {
  const [data, set] = useState<Overview>()
  const [busy, work] = useState('')
  const [error, fail] = useState('')
  const [folder, type] = useState<string>()
  const load = useCallback(() => get<Overview>('/api/accounts').then(set, (e) => fail(failure(e))), [])
  useEffect(() => void load(), [load])
  async function act(body: Record<string, unknown>, account = '') {
    work(account || 'add')
    fail('')
    try {
      const next = await post<Overview | Account>('accounts', { ...body, account })
      if ('accounts' in next) {
        set(next)
        type(undefined)
      } else set((old) => old && { ...old, accounts: old.accounts.map((c) => (c.account === account ? next : c)) })
    } catch (e) {
      // The login itself may have worked when only its usage could not be read.
      if (body.action === 'usage') await load()
      fail(failure(e))
    } finally {
      work('')
    }
  }
  return (
    <>
      <h3>Claude accounts</h3>
      <p className="small">
        Optional: add another Claude subscription next to your usual one, for example for work. It keeps its login in a
        folder of its own. New sessions then let you choose the account, the sidebar shows every account’s plan usage,
        and a session can continue on another account. A new, empty folder shares your conversations with the first
        account; a folder that already has its own sessions is used as it is. A folder without settings of your own
        follows your first account’s settings; one with them keeps them. Either way Simmer turns Remote Control and
        Claude’s non-essential network traffic off for it.
      </p>
      {!data && !error && <p className="small" role="status"><span className="control-spinner" /> Checking…</p>}
      {data?.error && <div className="new-error">{data.error}</div>}
      {data?.accounts.map((card) => <AccountCard key={card.account} card={card} busy={busy === card.account} act={act} />)}
      {data?.next && (folder == null ? (
        <div className="setup-check">
          <button type="button" disabled={!!busy} onClick={() => type(data.next!.folder)}>Add account</button>
        </div>
      ) : (
        <form className="setup-second" onSubmit={(e) => { e.preventDefault(); void act({ action: 'add', folder }) }}>
          <input type="text" value={folder} autoFocus aria-label="Folder for the new Claude account" onChange={(e) => type(e.target.value)} />
          <button type="submit" disabled={!!busy || !folder.trim()} data-tip="Use this folder for the account (made if it doesn’t exist)">
            {busy === 'add' ? 'Setting up…' : folder === data.next.folder ? 'Add ' + providerName(providerOf(data.next.account)) : 'Add this folder'}
          </button>
          <button type="button" disabled={!!busy} onClick={() => type(undefined)}>Cancel</button>
        </form>
      ))}
      {error && <div className="new-error" role="alert">{error}</div>}
    </>
  )
}
