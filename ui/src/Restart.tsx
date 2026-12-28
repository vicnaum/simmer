import { useEffect, useState } from 'react'
import { failure, notice, perform, post } from './actions'
import { panel } from './controls'
import { useStore } from './store'
import type { Session } from './types'

const modes = [
  ['bypassPermissions', 'Skip permission questions'],
  ['auto', 'Auto'],
  ['acceptEdits', 'Accept edits'],
  ['plan', 'Plan'],
  ['default', 'Ask'],
]

type Preview = { current: string | null; ticket: string; risks: string[] }

export function restartTarget(s: Session) {
  return { sid: s.sid, job: s.job, account: s.account || 'a' }
}

export function Restart({ s, busy, repair }: { s: Session; busy: boolean; repair?: boolean }) {
  const [target] = useState(() => ({ ...restartTarget(s), repair }))
  const [preview, show] = useState<Preview>()
  const [mode, choose] = useState('')
  const [confirmed, confirm] = useState(false)
  const [error, fail] = useState('')
  const risk = preview?.risks.length
  useEffect(() => {
    let active = true
    notice(target.sid, '')
    post<Preview>('restart', target).then(
      (result) => {
        if (!active) return
        show(result)
        choose(modes.some(([value]) => value === result.current) ? result.current || '' : '')
      },
      (e) => { if (active) fail(failure(e)) },
    )
    return () => { active = false }
  }, [target])
  function restart() {
    const current = useStore.getState().data?.sessions[s.key]
    if (!current || current.sid !== target.sid || current.job !== target.job ||
        (current.account || 'a') !== target.account) {
      fail('This session changed. Close this dialog and try again.')
      return
    }
    void perform(target.sid, 'restart:' + s.key, async () => {
      const result = await post<{ sid: string; mode: string }>('restart', {
        ...target, mode, ticket: preview?.ticket, confirm: confirmed,
      })
      if (result.sid !== target.sid || result.mode !== mode) throw Error('Could not verify the restart.')
      const active = useStore.getState().panel
      if (active?.kind === 'restart' && active.target === target.sid) panel()
      notice(target.sid, 'Restarted with ' + modes.find(([value]) => value === mode)?.[1] + '.')
    })
  }
  return (
    <>
      <h2 id="restart-title">{repair ? "Restart with Simmer’s features" : 'Restart with…'}</h2>
      <p>{s.title} · Claude {target.account.toUpperCase()}</p>
      {error ? <p role="alert">{error}</p> : !preview ? <p>Checking permissions…</p> : (
        <>
          <label>
            Permissions{' '}
            <select id="restart-mode" value={mode} disabled={busy || repair} onChange={(e) => choose(e.target.value)}>
              {!mode && <option value="" disabled>Choose a mode</option>}
              {modes.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
            </select>
          </label>
          {!mode && repair ? <p>Cannot verify permissions. Wait for Claude’s prompt and try again.</p> : !preview.current && <p>Claude’s current mode could not be verified. Choose a mode to restart.</p>}
          <p className="small">Keeps this conversation and account.</p>
          {!!risk && (
            <label>
              <input type="checkbox" checked={confirmed} disabled={busy} onChange={(e) => confirm(e.target.checked)} />
              {' '}I understand that restarting will stop {new Intl.ListFormat('en').format(preview.risks)}.
              Unfinished work will be lost.
            </label>
          )}
        </>
      )}
      <div className="row">
        <button disabled={busy} onClick={() => panel()}>Cancel</button>
        <button className="primary" disabled={busy || (repair && (!s.running || s.status !== 'idle')) || !!error || !mode || (!!risk && !confirmed)} onClick={restart}>
          {busy ? 'Restarting…' : 'Restart'}
        </button>
      </div>
    </>
  )
}
