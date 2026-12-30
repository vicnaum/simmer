import { groupActivity } from './unread'
import { Name } from './Menus'
import { startNew, startQuick, menu, projectAction, toggleSessionFold } from './controls'
import { dragHandlers } from './drag'
import { Fragment, memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { preferences, useStore } from './store'
import { working, sessionFoldNames, type Order } from './layout'
import { ago, fullTime, apiCostLabel, apiCostLine, apiNote, now, lvl, dur, mmss, weeklyPace, planWeek, sessionTotal, accountOf, accountsOf, providerName, providerOf } from './format'
import { Chev, drawer, resize, useClock } from './common'
import { SearchResults } from './SearchResults'
import { AskCount, QuietDot, SessionRow } from './Row'
import { openCount, useAsks } from './questions'
import type { Entry } from './plan'
import { useLayoutWorker } from './useLayoutWorker'
import { post } from './actions'
import { defaultAgent } from './newDefaults'

const Stats = memo(function Stats() {
  const data = useStore((s) => s.data)
  const error = useStore((s) => s.error)
  const onlyWorking = useStore((s) => s.prefs.onlyWorking)
  const counts = useMemo(() => {
    let busy = 0
    const open = []
    for (const row of Object.values(data?.sessions || {})) {
      if (working(row)) busy++
      if (row.running) open.push(row)
    }
    return { busy, open: open.length, total: sessionTotal(open) }
  }, [data?.sessions])
  if (error) return <span className="stats" role="alert">{error}</span>
  if (!data) return null
  return (
    <span className="stats" id="stats">
      <button
        className="working-toggle"
        aria-pressed={onlyWorking}
        data-tip={onlyWorking ? 'Show all sessions again' : 'Show only ongoing work and what needs you'}
        onClick={() => {
          if (!onlyWorking && useStore.getState().query) useStore.setState({ query: '' })
          preferences({ onlyWorking: !onlyWorking })
        }}
      >
        {counts.busy} working{onlyWorking ? ' ×' : ''}
      </button>
      {' · '}
      <span data-tip={['Sessions open in the background or in a terminal', counts.total].filter(Boolean).join('\n')}>{counts.open} open</span>
    </span>
  )
})
/** The name of a meter chooses what new sessions start on. */
function DefaultAgent({ id, name }: { id: string; name: string }) {
  const chosen = useStore((st) => defaultAgent(st.data)) === id
  const [state, set] = useState<'busy' | 'failed' | ''>('')
  return (
    <button
      type="button"
      className="uname"
      aria-pressed={chosen}
      disabled={state === 'busy'}
      data-tip={state === 'failed' ? 'That didn’t work. Click to try again' : chosen ? 'New sessions start on ' + name : 'Start new sessions on ' + name}
      onClick={() => {
        if (chosen) return
        set('busy')
        post('new-defaults', { agent: id }).then(() => set(''), () => set('failed'))
      }}
    >
      <i aria-hidden="true" />
      {name}
      {state === 'failed' && ' !'}
    </button>
  )
}
function Usage() {
  const selected = useStore((st) => st.selected)
  const enabled = useStore((st) => st.data?.usage_period)
  const Tag = enabled ? 'a' : 'div'
  const meters = useStore((s) => s.data?.usage)
  const time = useClock(30000)
  return (
    <div className="usage" id="usage">
      {meters &&
        [...accountsOf(meters).map(providerOf), 'codex'].map((provider) => {
          const name = providerName(provider)
          const meter = meters[provider]
          const url = '#usage/' + provider
          const five = provider.startsWith('claude-') && meter?.five_hour != null ? (
            <span className="usub">5-hour {Math.round(meter.five_hour)}%{meter.five_resets ? ' · resets in ' + dur(meter.five_resets - time) : ''}</span>
          ) : null
          const link = enabled
            ? {
                href: url,
                'aria-current': selected === url.slice(1) ? ('page' as const) : undefined,
                onClick: (e: React.MouseEvent) => {
                  if (e.metaKey || e.ctrlKey || e.shiftKey) return
                  e.preventDefault()
                  if (location.hash !== url) history.pushState({ usageBack: location.hash }, '', url)
                  window.dispatchEvent(new HashChangeEvent('hashchange'))
                },
              }
            : {}
          const used = meter?.week ?? null
          const pct = Math.round(used ?? 0),
            resets = meter?.resets
          const week = provider === 'codex' ? null : planWeek(accountOf(provider))
          const pace = used != null ? weeklyPace(used, resets ?? 0, time) : null
          const credits = meter?.reset_credits || 0
          return (
            <div className="umeter" key={name}>
              <DefaultAgent id={provider === 'codex' ? 'codex' : accountOf(provider)} name={name} />
              <Tag {...link} className="ureport" aria-label={enabled ? name + ' weekly usage report' : undefined}
                data-tip={enabled ? 'Open ' + name + ' weekly usage report' : 'Weekly plan usage'}>
                {used == null || !meter ? <span className="hint">no data yet</span> : <>
                  <span className="urow">
                    <span className="ubar" data-tip={pct + '% of the weekly plan used' + (week != null
                      ? ' ($' + (used * week / 100).toFixed(2) + ' of $' + week.toFixed(2) + ')' : '')}>
                      <i className={lvl(pct)} style={{ width: pct + '%' }} />
                    </span>
                    <span className="up">{pct}%</span>
                    {pace != null && (
                      <span data-tip="Usage pace compared to elapsed time in the weekly period" className={'pace ' + (pace > 1.25 ? 'red' : pace > 1 ? 'yellow' : 'green')}>
                        ×{pace.toFixed(2)}
                      </span>
                    )}
                  </span>
                  <span className="usub">
                    resets in {resets ? dur(resets - time) : '?'}
                    {credits > 0 && (
                      <>
                        {' '}
                        · {credits} reset{credits > 1 ? 's' : ''}
                        {meter.next_credit_expires
                          ? ' (1 expires in ' + dur(meter.next_credit_expires - time) + ')'
                          : ''}
                      </>
                    )}
                  </span>
                </>}
                {five}
              </Tag>
            </div>
          )
        })}
    </div>
  )
}
function Shortest({ times }: { times: string }) {
  const time = useClock(),
    until = Math.min(
      ...times
        .split(',')
        .map(Number)
        .filter((n) => n > time),
    )
  return Number.isFinite(until) ? (
    <span className="pst warmt" data-tip="shortest warm cache in this project">
      {mmss(until - time)}
    </span>
  ) : null
}
const Header = memo(function Header({
  path, closed, shown, folded, glow, asks, todos,
}: { path: string; closed: boolean; shown: number; folded: number; glow: string; asks: number; todos: number }) {
  const p = useStore((s) => s.data?.projects[path])
  const starring = useStore((st) => st.busy['starred:' + path])
  const archiving = useStore((st) => st.busy['archived:' + path])
  const badge = useStore((s) => s.sidebar.badges[path])
  if (!p || !badge) return null
  const { last, need, failed, busy, idle, times } = badge
  const toggleProject = () => preferences({
    projectClosed: { ...useStore.getState().prefs.projectClosed, [path]: !closed },
  })
  const cost = p.api_cost
    ? apiCostLine('Project total', p.api_cost) + (p.api_cost.usd == null ? '' : '\n' + apiNote(p.api_cost.usd, p.api_cost.usd_by_provider ?? 'a'))
    : ''
  const tip =
    p.short +
    '\n' +
    shown +
    ' shown · ' +
    folded +
    ' stopped' +
    (cost ? '\n' + cost : '')
  return (
    <div
      className={'ph' + (glow === 'unread' ? ' unread' : '')}
      onContextMenu={(e) => menu(e, { project: path })}
      data-tip={tip}
      tabIndex={0}
      aria-expanded={!closed}
      onKeyDown={(e) => {
        if (e.currentTarget === e.target && (e.key === 'Enter' || e.key === ' ')) {
          e.preventDefault()
          toggleProject()
        }
      }}
      onClick={(e) => {
        if (!(e.target as Element).closest('.star,.parch,input')) toggleProject()
      }}
    >
      <span className="pn">
        <Chev open={!closed} caret />
        <span className="pname" data-p={path} data-tip={tip + '\nDouble-click to rename'}>
          <Name where="project:" row={p}>
            {p.name}
          </Name>
        </span>
      </span>
      <span className="pr">
        {glow === 'quiet' && <QuietDot />}
        {asks > 0 && <AskCount n={asks} todos={todos} />}
        {!!(failed || need || busy || idle || times) && (
          <span className="pstat">
            {failed > 0 && (
              <span className="pst">
                <span className="dot failed" data-tip={failed + ' stopped by an error'} />
                {failed}
              </span>
            )}
            {need > 0 && (
              <span className="pst">
                <span className="dot waiting" data-tip={need + ' waiting for you'} />
                {need}
              </span>
            )}
            {busy > 0 && (
              <span className="pst">
                <span className="dot busy" data-tip={busy + ' working'} />
                {busy}
              </span>
            )}
            {idle > 0 && (
              <span className="pst">
                <span className="dot idle" data-tip={idle + ' open and idle'} />
                {idle}
              </span>
            )}
            {times && <Shortest times={times} />}
          </span>
        )}
        <button
          type="button"
          className={'star ' + (p.starred ? 'on' : '')}
          disabled={starring}
          aria-busy={starring || undefined}
          aria-pressed={!!p.starred}
          aria-label={'Star project ' + p.name}
          data-tip={p.starred ? 'Unstar project' : 'Star project'}
          onClick={() => projectAction(p, { starred: !p.starred })}
        >
          {starring ? <span className="control-spinner" aria-hidden="true" /> : p.starred ? '★' : '☆'}
        </button>
        <span
          className="parch"
          onClick={() => projectAction(p, { archived: !p.archived })}
          data-tip={
            p.archived
              ? 'Unarchive this project'
              : 'Mark this project as archived'
          }
        >
          {archiving ? (
            <span className="control-spinner" aria-hidden="true" />
          ) : p.archived ? (
            'unarchive'
          ) : (
            'archive'
          )}
        </span>
        {p.name !== p.folder && <span className="pf">{p.folder}</span>}
        {p.api_cost && (
          <span className="pcost" data-tip={cost}>
            {apiCostLabel(p.api_cost, true)}
          </span>
        )}
        <span className="pc" data-tip={last ? 'Last activity: ' + fullTime(last * 1000) : 'No activity yet'}>{ago(last)}</span>
      </span>
    </div>
  )
})
function positions() {
  const map = new Map<string, DOMRect>()
  document.querySelectorAll<HTMLElement>('#list .item,#list .ph').forEach((el) => {
    map.set(el.dataset.branch || el.parentElement!.dataset.p!, el.getBoundingClientRect())
  })
  return map
}
function capture(): Order {
  const projects = new Map<string, number>(), rows = new Map<string, number>()
  document.querySelectorAll<HTMLElement>('#list .proj').forEach((el, i) => projects.set(el.dataset.p!, i))
  document.querySelectorAll<HTMLElement>('#list .item[data-branch]').forEach((el, i) => {
    rows.set(el.dataset.branch!, i)
  })
  const roots = useStore.getState().sidebar.roots
  return { projects, rows, open: new Set(roots?.open), recent: new Set(roots?.recent) }
}

function expand(key: string, open: boolean, kind: 'workers' | 'stopped' = 'workers') {
  useStore.setState(({ expansion }) => ({
    expansion: { ...expansion, [kind]: { ...expansion[kind], [key]: open } },
  }))
}
function entry(row: Entry) {
  if ('branch' in row) return <SessionRow key={row.branch} {...row} toggle={expand} />
  return (
    <div key={'fold:' + row.parent} className="worker-fold-side">
      <button
        className="worker-fold-toggle"
        data-tip={row.open ? 'Hide these stopped workers' : 'Show older stopped workers under this session'}
        aria-expanded={row.open}
        onClick={() => expand(row.parent, !row.open, 'stopped')}
      >
        <Chev open={row.open} /> {row.stopped} stopped
      </button>
    </div>
  )
}
function group(id: string) {
  return <Group key={id} id={id} />
}
const Group = memo(function Group({ id }: { id: string }) {
  const sectionData = useStore((s) => s.sidebar.groups[id])
  // A collapsed project glows when one of its own sessions (not a worker) has an unread answer.
  const glow = useStore((st) => sectionData?.closed ? groupActivity(sectionData.own, st) : '')
  // The same for open questions to you: a count for what the closed part hides.
  const marks = useAsks((st) => st.marks)
  const hidden = (keys: string[], kind?: 'todo') => (st: ReturnType<typeof useStore.getState>) =>
    keys.reduce((sum, key) => sum + openCount(st.data?.sessions[key], marks, st.local, kind), 0)
  const todos = useStore(hidden(sectionData?.closed ? sectionData.own : [], 'todo'))
  const asks = useStore(hidden(sectionData?.closed ? sectionData.own : []))
  const foldTodos = useStore((st) =>
    (sectionData?.folds || []).map((f) => (f.open ? 0 : hidden(f.keys, 'todo')(st))).join(' '),
  ).split(' ')
  const foldAsks = useStore((st) =>
    (sectionData?.folds || []).map((f) => (f.open ? 0 : hidden(f.keys)(st))).join(' '),
  ).split(' ')
  const foldGlow = useStore((st) =>
    (sectionData?.folds || []).map((f) => f.open ? '' : groupActivity(f.keys, st)).join(' '),
  )
  if (!sectionData) return null
  const {
    path,
    closed,
    sub,
    shown,
    folded,
    children,
    top,
    folds,
  } = sectionData
  return (
    <div
      className={['proj', closed && 'collapsed', !shown && 'dormant', sub && 'subproj']
        .filter(Boolean)
        .join(' ')}
      data-p={path}
    >
      <Header path={path} closed={closed} shown={shown} folded={folded} glow={glow} asks={asks} todos={todos} />
      {!closed && (
        <div className="items">
          {children.map(group)}
          <div className="zone" data-zone="keep" data-p={path}>
            {top.map(entry)}
          </div>
          <div className="session-fold-line">
            {sessionFoldNames.map((kind) => {
              const fold = folds.find((part) => part.kind === kind)
              const signal = fold && foldGlow.split(' ')[folds.indexOf(fold)]
              if (!fold && kind === 'older') return null
              return (
                <button
                  key={kind}
                  className={'zone session-fold-toggle' + (fold ? '' : ' empty-fold') + (signal === 'unread' ? ' unread' : '')}
                  data-zone={kind}
                  data-p={path}
                  aria-expanded={fold?.open}
                  aria-disabled={!fold || undefined}
                  data-tip={fold
                    ? (fold.open ? 'Hide ' : 'Show ') + fold.count + ' ' + kind + ' sessions'
                    : kind === 'recent' ? 'Drop here to star this session' : 'Drop here to archive this session'}
                  onClick={() => fold && toggleSessionFold(path, kind)}
                >
                  {fold ? <><Chev open={fold.open} /> {fold.count} {kind}{' '}
                      {signal === 'quiet' && <QuietDot />}
                      {+foldAsks[folds.indexOf(fold)] > 0 && <AskCount todos={+foldTodos[folds.indexOf(fold)]} n={+foldAsks[folds.indexOf(fold)]} />}</>
                    : kind === 'recent' ? 'Drop to star' : 'Drop to archive'}
                </button>
              )
            })}
          </div>
          {folds.map(({ kind, rows }) => rows.length > 0 && (
            <div className={'zone session-fold-rows ' + kind} data-p={path} data-zone={kind} key={kind}>
              {rows.map(entry)}
            </div>
          ))}
        </div>
      )}
    </div>
  )
})
const ProjectList = memo(function ProjectList() {
  const roots = useStore((s) => s.sidebar.roots)
  if (!roots) return <div className="small sidebar-empty">Scanning sessions…</div>
  const { needs, open, recent, rest, recentPaths, restCount, allProjects, searching, filter } = roots
  return (
    <>
      {open.map(group)}
      {(recent.length > 0 || filter) && (
        <>
          <RecentHead paths={recentPaths} />
          {recent.map(group)}
        </>
      )}
      {searching && !needs.length && !open.length && (
        <div className="small sidebar-empty">No matches in the session list.</div>
      )}
      {filter && rest.length > 0 && (
        <>
          <div className="side-label">Older</div>
          {rest.map(group)}
        </>
      )}
      {filter && !recent.length && !rest.length && <div className="small sidebar-empty">No closed project with that name.</div>}
      {!filter && restCount > 0 && (
        <>
          <button
            className="more-line archgroup"
            aria-expanded={allProjects}
            data-tip={allProjects ? 'Hide older and archived projects' : 'Show older and archived projects'}
            onClick={() => preferences({ allProjects: !allProjects })}
          >
            <Chev open={allProjects} /> All projects ({restCount})
          </button>
          {rest.length > 0 && <div className="archived-projects">{rest.map(group)}</div>}
        </>
      )}
    </>
  )
})

function SearchField() {
  const query = useStore((state) => state.query)
  const active = useRef<HTMLAnchorElement | null>(null)
  function clear() {
    active.current?.closest('.item,.conversation-hit')?.classList.remove('search-active')
    active.current = null
  }
  return (
    <input
      type="search"
      id="q"
      aria-label="Search sessions and conversations"
      data-tip="Search sessions and conversations (⌘K). Use arrow keys to select, Enter to open, or Esc to clear."
      placeholder="Search sessions and conversations"
      value={query}
      onChange={(e) => {
        clear()
        if (e.target.value.trim() && useStore.getState().prefs.onlyWorking)
          preferences({ onlyWorking: false })
        useStore.setState({ query: e.target.value })
      }}
      onBlur={clear}
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return
        if (e.key === 'Escape') {
          e.preventDefault()
          e.stopPropagation()
          clear()
          useStore.setState({ query: '' })
        } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          const rows = [...document.querySelectorAll<HTMLAnchorElement>('#list .item .t > a[data-sid],#list a[data-search-result]')]
          if (!rows.length) return
          e.preventDefault()
          const i = rows.indexOf(active.current!)
          clear()
          const next = i < 0 && e.key === 'ArrowUp' ? rows.length - 1
            : Math.min(rows.length - 1, Math.max(0, i + (e.key === 'ArrowUp' ? -1 : 1)))
          active.current = rows[next]
          active.current.closest('.item,.conversation-hit')?.classList.add('search-active')
          active.current.scrollIntoView({ block: 'nearest' })
        } else if (e.key === 'Enter' && active.current?.isConnected) {
          e.preventDefault()
          active.current.click()
        }
      }}
    />
  )
}
/** The heading above the projects without open sessions: fold them to their names, or find one by name. */
function RecentHead({ paths }: { paths: string[] }) {
  const filter = useStore((st) => st.projectFilter)
  return (
    <div className="recent-head">
      <h2 className="side-label">Recent projects</h2>
      <input
        type="search"
        aria-label="Filter projects"
        data-tip="Find a project without open sessions by its name or folder, also among the older ones. Esc clears it."
        placeholder="Filter…"
        value={filter}
        onChange={(e) => useStore.setState({ projectFilter: e.target.value })}
        onKeyDown={(e) => {
          if (e.key !== 'Escape' || e.nativeEvent.isComposing) return
          e.preventDefault()
          e.stopPropagation()
          useStore.setState({ projectFilter: '' })
        }}
      />
      <FoldAll only={paths} />
    </div>
  )
}
/** Folds every project, or only the given ones, down to their names. */
export function FoldAll({ only }: { only?: string[] }) {
  const within = (all: string[]) => only || all
  const paths = useStore((st) => within(Object.keys(st.data?.projects || {})).join('\n'))
  const what = only ? 'these projects' : 'all projects'
  const allClosed = useStore((st) => {
    const all = within(Object.keys(st.data?.projects || {}))
    return all.length > 0 && all.every((path) => st.prefs.projectClosed[path])
  })
  if (!paths) return null
  const set = (closed: boolean) =>
    preferences({
      projectClosed: {
        ...useStore.getState().prefs.projectClosed,
        ...Object.fromEntries(paths.split('\n').map((path) => [path, closed])),
      },
    })
  return (
    <button
      className="fold-all"
      data-tip={allClosed ? 'Expand ' + what : 'Collapse ' + what + ', to see just their names'}
      aria-label={(allClosed ? 'Expand ' : 'Collapse ') + what}
      onClick={() => set(!allClosed)}
      style={{ fontSize: 12, padding: '2px 6px', lineHeight: 0 }}
    >
      <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true" fill="none" stroke="currentColor"
        strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
        {allClosed
          ? <path d="M4 3.5l3 3 3-3M4 8l3 3 3-3" />
          : <path d="M4 6.5l3-3 3 3M4 11l3-3 3 3" />}
      </svg>
    </button>
  )
}

export const Sidebar = memo(function Sidebar() {
  const holding = useStore((s) => !!s.context || !!s.rename)
  const applied = useStore((s) => s.layoutApplied)
  const [order, setOrder] = useState<Order>(),
    timer = useRef(0)
  useLayoutWorker(order)
  const before = useRef<Map<string, DOMRect> | null>(null)
  useLayoutEffect(() => {
    const prior = before.current
    if (order || !prior) return
    before.current = null
    document.querySelectorAll<HTMLElement>('#list .item,#list .ph').forEach((el) => {
      const old = prior.get(el.dataset.branch || el.parentElement!.dataset.p!)
      if (!old) return
      const rect = el.getBoundingClientRect(),
        dx = old.left - rect.left,
        dy = old.top - rect.top
      if (dx || dy)
        el.animate([{ transform: 'translate(' + dx + 'px,' + dy + 'px)' }, { transform: 'none' }], {
          duration: 150,
          easing: 'ease',
        })
    })
  }, [applied])
  function freeze() {
    clearTimeout(timer.current)
    if (!order) setOrder(capture())
  }
  function release() {
    clearTimeout(timer.current)
    timer.current = window.setTimeout(() => {
      if (useStore.getState().context || document.querySelector('.session-drag-source,#rename-input')) return
      const side = document.querySelector('aside')
      if (!side?.matches(':hover') && !side?.contains(document.activeElement)) {
        if (!matchMedia('(prefers-reduced-motion: reduce)').matches) before.current = positions()
        setOrder(undefined)
      }
    }, 1500)
  }
  useEffect(() => {
    if (holding) freeze()
    else if (order) release()
  }, [holding])
  useEffect(() => () => clearTimeout(timer.current), [])
  const size = useMemo(() => resize(), [])
  return (
    <aside
      id="session-list"
      onDragStart={freeze}
      onDragEnd={release}
      onPointerEnter={freeze}
      onPointerLeave={release}
      onFocus={freeze}
      onBlur={release}
    >
      <div className="resizer" data-tip="Drag to resize the sidebar. Double-click to reset." id="resizer" {...size} />
      <div className="side-head">
        <div className="brand">
          <h1>Simmer</h1>
          <Stats />
          <span style={{ marginLeft: 'auto' }} />
          <FoldAll />
          <a
            className="gear"
            href="#settings"
            data-tip="Settings"
            aria-label="Settings"
          >
            ⚙
          </a>
          <button aria-label="Quick session" data-tip="Quick session: just ask something, no project needed (⇧⌘N)" onClick={startQuick} style={{ fontSize: 12, padding: '2px 7px' }}>
            ⚡
          </button>
          <button data-tip="Start a new session (⌘N)" onClick={() => startNew()} style={{ fontSize: 12, padding: '2px 9px' }}>
            ＋ New
          </button>
          <button className="drawer-close" data-tip="Return to the conversation (Esc)" aria-label="Close session list" onClick={() => drawer(false)}>
            Close
          </button>
        </div>
        <SearchField />
      </div>
      <div className="list" id="list" {...dragHandlers}>
        <ProjectList />
        <SearchResults />
      </div>
      <Usage />
    </aside>
  )
})
