import { useSeenTracker } from './unread'
import { ImageMenu } from './ImageMenu'
import { Weekly } from './Usage'
import { New } from './New'
import { Setup, useNeedsSetup } from './Setup'
import { startNew, startQuick, runCommand } from './controls'
import { Tooltip } from './Tooltip'
import { Context } from './Menus'
import { Modal } from './Panels'
import { recover } from './delivery'
import { memo, useMemo, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { load, useStore, resolve, needs, reveal } from './store'
import { connect } from './stream'
import { parseSearchHref } from './search'
import { Sidebar } from './Sidebar'
import { Conversation } from './Conversation'
import { StatusDot, Menu, Warnings, href, drawer, initWidths } from './common'
import { k, sessionTotal } from './format'
import type { Session } from './types'
import './style.css'

const Summary = memo(function Summary({ s }: { s: Session }) {
  const path = s.cwd.replace(/^\/Users\/[^/]+/, '~')
  return (
    <a className="ovrow" href={href(s)} data-sid={s.sid}>
      <StatusDot status={s.running ? s.status : 'closed'} />
      <span className="overview-row-title">
        {s.title}
        {s.agent_only && (
          <>
            {' '}
            <span className="tag tag-agent" data-tip="Started by an agent">agent</span>
          </>
        )}
      </span>
      <span className="small overview-row-path" data-tip={path}>
        {path}
        {s.ctx ? ' · ' + k(s.ctx) : ''}
      </span>
    </a>
  )
})
const Overview = memo(function Overview() {
  const data = useStore((s) => s.data)
  const dialogs = data?.dialogs
  const rows = useMemo(() => {
    const active: Session[] = []
    if (data)
      for (const path of data.order)
        for (const key of data.projects[path].sessions) {
          const row = data.sessions[key]
          if (row && (row.running || needs(row, data))) active.push(row)
        }
    return active
  }, [data])
  if (!dialogs) return <div className="empty">Reading your sessions… The first time can take a minute.</div>
  const waiting = (s: Session) => s.status === 'waiting' || dialogs.some((d) => d.sid === s.sid)
  const need = rows.filter(waiting),
    run = rows.filter((s) => !waiting(s))
  const row = (s: Session) => <Summary key={s.key} s={s} />
  return (
    <div className="overview">
      <Menu />
      <h2 style={{ margin: 0 }}>Sessions</h2>
      <a className="small" href="#settings" data-tip="Agents, permissions for new sessions and teamwork">Settings</a>
      <Warnings />
      <h3>Need you ({need.length})</h3>
      {need.length ? need.map(row) : <div className="small">Nothing waiting.</div>}
      <h3 data-tip={sessionTotal(run)}>Running ({run.length})</h3>
      {run.map(row)}
    </div>
  )
})
function navigate() {
  const searchHit = parseSearchHref(location.hash)
  let selected = searchHit?.key || ''
  if (!searchHit) {
    try {
      selected = decodeURIComponent(location.hash.slice(1))
    } catch {}
  }
  useStore.setState({ selected, searchHit, drawer: false, newFolder: undefined, rename: undefined })
}
function App() {
  useSeenTracker()
  const days = 3650
  const menu = useStore((s) => s.drawer)
  const folder = useStore((st) => st.newFolder)
  const quick = useStore((st) => !!st.newQuick)
  const selected = useStore((s) => s.selected)
  const searchHit = useStore((s) => s.searchHit)
  const provider = !searchHit && /^usage\/(claude(-[b-z])?|codex)$/.test(selected) ? selected.slice(6) : ''
  const original = !searchHit && selected.startsWith('distill:')
  const session = useStore((s) => resolve(s.data, selected))
  const ready = useStore((s) => !!s.data)
  const needsSetup = useNeedsSetup(),
    settings = needsSetup || selected === 'settings'
  const [retry, setRetry] = useState(0)
  const known = useStore((s) => s.known[selected])
  const sid = provider || settings
    ? ''
    : original
      ? selected.slice(8)
      : session?.sid || searchHit?.sid || known?.sid || (ready ? selected : '')
  useLayoutEffect(initWidths, [])
  useEffect(() => connect(days, sid), [days, sid, retry])
  // Opening a session unfolds its project, so the list shows where you are. The first page load keeps your folds.
  const shown = useRef('')
  useEffect(() => {
    if (!session) return
    if (shown.current && shown.current !== session.key) reveal(session)
    shown.current = session.key
  }, [session?.key])
  useEffect(() => {
    if (!searchHit && session && session.key !== selected) {
      history.replaceState(null, '', href(session))
      navigate()
    }
  }, [session, selected, searchHit])
  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || document.querySelector('dialog[open],#lightbox')) return
      if (event.key === 'Escape' && useStore.getState().drawer) drawer(false)
      if (event.metaKey && event.shiftKey && !event.ctrlKey && !event.altKey && event.key.toLowerCase() === 'n') {
        event.preventDefault()
        startQuick()
        return
      }
      if (!event.metaKey || event.shiftKey || event.ctrlKey || event.altKey) return
      switch (event.key.toLowerCase()) {
        case 'n':
          event.preventDefault()
          startNew()
          break
        case 'k': {
          event.preventDefault()
          const input = document.getElementById('q')
          if (input?.getClientRects().length) input.focus()
          else {
            drawer(true, false)
            requestAnimationFrame(() => input?.focus())
          }
          break
        }
      }
    }
    window.addEventListener('hashchange', navigate)
    window.addEventListener('keydown', escape)
    document.addEventListener('click', runCommand)
    return () => {
      window.removeEventListener('hashchange', navigate)
      window.removeEventListener('keydown', escape)
      document.removeEventListener('click', runCommand)
    }
  }, [])
  return (
    <div className={'app' + (menu ? ' side' : '')} id="app">
      <ImageMenu />
      <Sidebar />
      <main
        id="main"
        onClick={() => {
          if (menu) drawer(false, false)
        }}
      >
        {needsSetup ? (
          <Setup />
        ) : folder !== undefined ? (
          <New key={quick + folder} folder={folder} quick={quick} />
        ) : settings ? (
          <Setup />
        ) : provider ? (
          <Weekly key={provider} provider={provider} />
        ) : sid ? (
          <Conversation
            key={original ? 'source:' + sid : sid}
            sid={sid}
            original={original}
            searchHit={searchHit}
            s={original ? undefined : session}
            retry={() => setRetry((r) => r + 1)}
          />
        ) : (
          <Overview />
        )}
      </main>
      <Context />
      <Modal />
    </div>
  )
}
document.body.classList.toggle('hide-tools', load('sess.hide-tools', false))
navigate()
recover()
createRoot(document.getElementById('root')!).render(
  <>
    <App />
    <Notice />
    <Tooltip />
  </>,
)

function Notice() {
  const message = useStore((st) => st.flash)
  const undo = useStore((st) => st.undo)
  useEffect(() => {
    if (!message) return
    const id = setTimeout(() => useStore.setState({ flash: '' }), 5000)
    return () => clearTimeout(id)
  }, [message])
  return (
    <div id="action-notice" role="status">
      {message}
      {undo.map((item) => (
        <div className="undo-notice" key={item.id}>
          <span data-tip={item.title}>{item.message}</span> ·{' '}
          <button data-tip={'Undo for ' + item.title} onClick={item.run}>Undo</button>
        </div>
      ))}
    </div>
  )
}
