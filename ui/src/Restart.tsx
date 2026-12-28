import { useEffect, useState } from 'react'
import { failure, notice, perform, post, report } from './actions'
import { leftoverWork, panel } from './controls'
import { resolve, useStore } from './store'
import type { Session } from './types'

const modes = [
  ['bypassPermissions', 'Skip permission questions'],
  ['auto', 'Auto'],
  ['acceptEdits', 'Accept edits'],
  ['plan', 'Plan'],
  ['default', 'Ask'],
]

export type Preview = { current: string | null; ticket: string; risks: string[] }

export function restartTarget(s: Session) {
  return { sid: s.sid, job: s.job, account: s.account || 'a' }
}

export function conversion(s: Session, key: string, progress: string, work: () => Promise<void>) {
  const update = (value?: { progress?: string; error?: string }) =>
    useStore.setState(st => ({ conversions: { ...st.conversions, [s.sid]: value } }))
  return perform(s.sid, key, async () => {
    update({ progress })
    try {
      await work()
      update()
    } catch (e) {
      update({ error: failure(e) })
      const active = useStore.getState().panel
      if (active?.repair && active.target === s.sid) panel()
      throw e
    }
  })
}

export function continueSession(s: Session, stopped: boolean) {
  return conversion(s, stopped ? 'resume:' + s.sid : 'life:' + s.key,
    stopped ? 'Starting the session again…' : 'Moving the conversation to Simmer…', async () => {
      const result = stopped ? await post('resume', { sid: s.sid, recover: true }) : await post('move', { sid: s.sid })
      report(s.sid, result)
      notice(s.sid, stopped ? 'Session started again.' : 'Moved to background.')
    })
}

export function repairSession(s: Session) {
  return conversion(s, 'restart:' + s.key, 'Restarting with Simmer’s features…', async () => {
    const result = await post<Preview | { sid: string; mode: string }>('restart', {
      ...restartTarget(s), repair: true, start: true,
    })
    if ('risks' in result) {
      const state = useStore.getState()
      const current = resolve(state.data, state.selected)
      if (!state.panel && current?.sid === s.sid && current.key === s.key && current.job === s.job)
        panel({ kind: 'restart', key: s.key, target: s.sid, repair: result })
      else notice(s.sid, 'Restart paused. Review the background work by clicking Restart again.')
      return
    }
    if (result.sid !== s.sid || !result.mode) throw Error('Could not verify the restart.')
    notice(s.sid, 'Restarted with Simmer’s features.')
  })
}

export function Restart({ s, busy, repair }: { s: Session; busy: boolean; repair?: Preview }) {
  const [target] = useState(() => ({ ...restartTarget(s), repair: repair ? true : undefined }))
  const [preview, show] = useState<Preview | undefined>(repair)
  const [mode, choose] = useState(repair?.current || '')
  const [confirmed, confirm] = useState(false)
  const [error, fail] = useState('')
  const risk = preview?.risks.length
  useEffect(() => {
    if (repair) return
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
  }, [target, repair])
  function restart() {
    const current = useStore.getState().data?.sessions[s.key]
    if (!current || current.sid !== target.sid || current.job !== target.job ||
        (current.account || 'a') !== target.account) {
      fail('This session changed. Close this dialog and try again.')
      return
    }
    const run = async () => {
      const result = await post<{ sid: string; mode: string }>('restart', {
        ...target, mode, ticket: preview?.ticket, confirm: confirmed,
      })
      if (result.sid !== target.sid || result.mode !== mode) throw Error('Could not verify the restart.')
      const active = useStore.getState().panel
      if (active?.kind === 'restart' && active.target === target.sid) panel()
      notice(target.sid, 'Restarted with ' + modes.find(([value]) => value === mode)?.[1] + '.')
    }
    if (repair) void conversion(s, 'restart:' + s.key, 'Restarting with Simmer’s features…', run)
    else void perform(target.sid, 'restart:' + s.key, run)
  }
  return (
    <>
      <h2 id="restart-title">{repair ? "Restart with Simmer’s features" : 'Restart with…'}</h2>
      <p>{s.title} · Claude {target.account.toUpperCase()}</p>
      {error ? <p role="alert">{error}</p> : !preview ? <p>Checking permissions…</p> : (
        <>
          <label>
            Permissions{' '}
            <select id="restart-mode" value={mode} disabled={busy || !!repair} onChange={(e) => choose(e.target.value)}>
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
        <button className="primary" disabled={busy || (!!repair && (!s.running || (s.status !== 'idle' && !leftoverWork(s)))) || !!error || !mode || (!!risk && !confirmed)} onClick={restart}>
          {busy ? 'Restarting…' : 'Restart'}
        </button>
      </div>
    </>
  )
}
