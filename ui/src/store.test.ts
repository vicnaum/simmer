import { expect, test } from 'vitest'
import { append, apply, receive, reveal, useStore } from './store'
import { organize, type SessionFold } from './layout'
import type { Snapshot, Session } from './types'
const row = (key: string, fields: Partial<Session> = {}) =>
  ({
    key,
    sid: key,
    cwd: '/project',
    state: 'active',
    role: 'session',
    running: true,
    status: 'idle',
    ...fields,
  }) as Session
function snapshot(): Snapshot {
  const sessions = {
    parent: row('parent'),
    worker: row('worker', { parent: 'parent', role: 'worker', cwd: '/project/tree' }),
  }
  const projects = Object.fromEntries(
    Object.values(sessions).map((s) => [
      s.cwd,
      { cwd: s.cwd, short: s.cwd, name: s.cwd, folder: s.cwd, last: 0, sessions: [s.key] },
    ]),
  )
  return {
    projects,
    order: Object.keys(projects),
    sessions,
    dialogs: [],
    usage: {},
    warnings: [],
    totals: { running: 2 },
    codex: true,
    codex_models: [],
    days: 3650,
    now: Date.now() / 1000,
  }
}
test('only changed rows get new references, null deletes, nested values replace', () => {
  const data = snapshot()
  const next = apply(data, { sessions: { parent: { agent: null, ctx: 123 } }, usage: { claude: null } })
  expect(next.sessions.worker).toBe(data.sessions.worker)
  expect(next.sessions.parent).not.toBe(data.sessions.parent)
  expect(next.sessions.parent.agent).toBeNull()
  expect(next.projects).toBe(data.projects)
  expect(apply(next, { sessions: { worker: null } }).sessions.worker).toBeUndefined()
})
test('patch preserves pending overlay and skips layout work for text changes', () => {
  receive('snapshot', snapshot())
  const previous = useStore.getState()
  useStore.setState({ optimistic: { sessions: { parent: { title: 'pending' } } } })
  receive('patch', { sessions: { parent: { last_prompt: 'p' } } })
  expect(useStore.getState().layoutRevision).toBe(previous.layoutRevision)
  // A new title can move the row: open sessions are listed by name.
  receive('patch', { sessions: { parent: { title: 'old', last_prompt: 'p' } } })
  const next = useStore.getState()
  expect(next.layoutRevision).not.toBe(previous.layoutRevision)
  expect(next.data?.sessions.parent.title).toBe('pending')
  expect(next.server?.sessions.parent.title).toBe('old')
  useStore.setState({ optimistic: {} })
})
test('nested worktree, workers of a sleeping or archived lead, and search', () => {
  const data = snapshot()
  expect(organize(data, false, '').kids.get('parent')).toEqual([data.sessions.worker])
  data.sessions.worker.last_prompt = 'match'
  const search = organize(data, false, 'match')
  expect(search.open[0].top).toEqual([data.sessions.parent])
  expect(search.kids.get('parent')).toEqual([data.sessions.worker])
  data.sessions.parent.running = false
  data.sessions.parent.agent_only = true
  data.sessions.worker.running = true
  for (const state of ['active', 'done']) {
    // A worker never stands alone: its lead stays in sight with it, asleep or archived.
    data.sessions.parent.state = state
    const view = organize(data, false, '')
    expect(view.kids.get('parent')).toEqual([data.sessions.worker])
    expect(view.open[0].top).toEqual([data.sessions.parent])
  }
  // A session the user talks to is not folded away under an archived lead.
  data.sessions.worker.agent_only = false
  const own = organize(data, false, '')
  expect(own.kids.get('parent')).toBeUndefined()
  // its folder is a project of its own, below the lead's
  expect(own.open.flatMap((p) => [p, ...p.children]).some((p) => p.top.includes(data.sessions.worker))).toBe(true)
})
test('a session stopped by an error is counted in the header and under its lead, until it works again or is archived', () => {
  const data = snapshot(), { worker } = data.sessions
  const counted = () => {
    const p = plan(data, { prefs: useStore.getState().prefs, query: '', expansion: { workers: {}, stopped: {} }, selected: '' } as never)
    return [Object.values(p.badges).reduce((n, b) => Math.max(n, b.failed), 0),
      Object.values(p.groups).flatMap((g) => g.top).reduce((n, r) => n + ('failed' in r ? r.failed : 0), 0)]
  }
  expect(counted()).toEqual([0, 0])
  Object.assign(worker, { failed: 'context', running: true, status: 'idle', agent_only: true })
  expect(counted()).toEqual([1, 1])
  worker.status = 'busy'
  expect(counted()).toEqual([0, 0])
  worker.downgraded = { from: 'claude-opus-5-6', to: 'claude-opus-4-8' }
  expect(counted()).toEqual([1, 1]) // on a weaker model it counts while it works, too
  Object.assign(worker, { status: 'closed', running: false })
  expect(counted()).toEqual([0, 0]) // a closed worker is just over
  Object.assign(worker, { status: 'idle', running: true, state: 'done' })
  expect(counted()).toEqual([0, 0])
})
test('incremental windows retain history, errors keep cursor, rewind invalidates earlier requests', () => {
  const row = { k: 'text', pos: 1, text: 'hi', ts: 0 }
  const first = append(undefined, { rows: [row], start: 42, end: 'a:1' })
  const second = append(first, { rows: [row], start: null, end: 'a:2' })
  expect(second.rows).toHaveLength(2)
  expect(second.start).toBe(42)
  const failed = append(second, { error: 'retry' })
  expect(failed.end).toBe('a:2')
  const replacement = append(failed, { rows: [], start: 0, end: 'b:1', replace: true })
  expect(replacement.error).toBeUndefined()
  expect(replacement.generation).toBeGreaterThan(first.generation)
  expect(replacement.rows).toHaveLength(0)
})

import { plan, changes, updatePlan, type Settings } from './plan'
import { rank } from './layout'
test('folded workers keep counts without row entries', () => {
  const data = snapshot()
  const prefs = { ...useStore.getState().prefs, projectClosed: {} }
  const settings = { query: '', prefs, expansion: { workers: { parent: false }, stopped: {} } }
  data.sessions.worker.running = false
  const open = plan(data, settings)
  expect(open.groups['/project'].top).toMatchObject([{ branch: 'parent', count: 1, open: false }])
  expect(open.badges['/project'].idle).toBe(1)
  data.sessions.worker.warm_until = Date.now() / 1000 + 60
  const next = plan(data, settings)
  const merged = updatePlan(open, changes(open, next))
  expect(merged.groups).toBe(open.groups)
  expect(merged.roots).toBe(open.roots)
  expect(merged.badges).toEqual(next.badges)
})
test('activity re-sorts stopped rows, never running ones', () => {
  const r = row('a', { running: true, started_at: 1, last_activity: 120 })
  const compare = (s: Session) => rank(s, false)
  expect(compare({ ...r, started_at: 70, req_sent: 80, last_activity: 181 })).toBe(compare(r))
  r.running = false
  expect(compare({ ...r, last_activity: 180 })).not.toBe(compare(r))
})
import { display } from './store'
test('pending relocation preserves other changes to the same projects', () => {
  const data = snapshot()
  data.sessions.new = row('new')
  data.projects['/project'].sessions.push('new')
  const moved = display(data, { sessions: { parent: { cwd: '/project/tree' } } })
  expect(moved.projects['/project'].sessions).toEqual(['new'])
  expect(moved.projects['/project/tree'].sessions).toEqual(['parent', 'worker'])
  expect(data.projects['/project'].sessions).toEqual(['parent', 'new'])
})

test('Working shows turns, background tasks and the parents of working workers, nothing idle', () => {
  const data = snapshot()
  const prefs = { ...useStore.getState().prefs, onlyWorking: true }
  const settings = { query: '', prefs, expansion: { workers: {}, stopped: {} } }
  const base = { running: true, status: 'idle', pending: [] }
  Object.assign(data.sessions.parent, base)
  Object.assign(data.sessions.worker, base)
  expect(plan(data, settings).groups['/project']).toBeUndefined()
  data.sessions.worker.status = 'busy'
  expect(plan(data, settings).groups['/project'].top).toMatchObject([
    { branch: 'parent', count: 1, busy: 1, open: true },
    { branch: 'worker', kid: true },
  ])
  data.sessions.worker.status = 'idle'
  data.sessions.parent.pending = ['Bash "build"']
  expect(plan(data, settings).groups['/project'].top).toMatchObject([{ branch: 'parent', count: 0 }])
})

function browseSettings(data: Snapshot, collapse = false): Settings {
  return {
    query: '',
    prefs: {
      onlyWorking: false,
      allProjects: true,
      sessionFolds: {},
      projectClosed: Object.fromEntries(Object.keys(data.projects).map((path) => [path, collapse])),
    },
    expansion: { workers: {}, stopped: {} },
  }
}
function browsable(data: Snapshot, collapse = false) {
  return plan(data, browseSettings(data, collapse))
}
function listedRows(sidebar: ReturnType<typeof browsable>) {
  return [
    ...sidebar.roots.needs,
    ...Object.values(sidebar.groups).flatMap((group) => [...group.top, ...group.folds.flatMap((fold) => fold.rows)]),
  ].flatMap((entry) => 'branch' in entry ? [entry.branch] : [])
}

test('each project appears once across open, recent, other and nested projects', () => {
  const data = snapshot()
  const main = data.projects['/project']
  main.starred = true
  const recent = '/recent'
  data.projects[recent] = { ...main, cwd: recent, sessions: ['recent'], starred: false }
  data.sessions.recent = row('recent', { cwd: recent, running: false, last_activity: Date.now() / 1000 })
  const other = '/project/old'
  data.projects[other] = { ...main, cwd: other, sessions: [], starred: false, archived: true }
  data.order = ['/project', '/project/tree', recent, other, '/project']
  const result = browsable(data)
  const paths = [
    ...result.roots.open, ...result.roots.recent, ...result.roots.rest,
    ...Object.values(result.groups).flatMap((group) => group.children),
  ]
  expect(paths.sort()).toEqual(['/project', '/project/old', '/project/tree', '/recent'])
  // '/project/tree' only holds a worker, which is listed under its lead in '/project'.
  expect(result.roots.restCount).toBe(2)
})
test('a running worker is represented in the collapsed summary of its parent', () => {
  const data = snapshot()
  data.projects['/project'].archived = true
  data.projects['/project/tree'].archived = true
  data.sessions.parent.running = false
  data.sessions.worker.state = 'done'
  data.sessions.worker.status = 'busy'
  const result = browsable(data)
  expect(result.groups['/project'].closed).toBe(false)
  expect(result.groups['/project'].top).toMatchObject([
    { branch: 'parent', count: 1, busy: 1, need: 0, open: false, foldable: true },
  ])
  expect(listedRows(result)).toEqual(['parent'])
})
test('waiting sessions stay in place, marked waiting, using both dialog and status signals', () => {
  const data = snapshot()
  data.sessions.worker.agent_only = true
  data.sessions.parent.status = 'waiting'
  data.dialogs.push({ id: 'dialog', sid: 'worker' } as Snapshot['dialogs'][number])
  const result = browsable(data)
  // No separate "Needs you" list.
  expect(result.roots.needs).toEqual([])
  expect(result.groups['/project'].top).toMatchObject([{ branch: 'parent', waiting: true }])
  expect(listedRows(result)).toEqual(['parent'])
})
test('a lead waiting for an answer keeps its running workers under it', () => {
  const data = snapshot()
  data.sessions.parent.status = 'waiting'
  const result = browsable(data)
  expect(result.roots.needs).toEqual([])
  // The worker is not set loose at the project's top level.
  expect(result.groups['/project'].top.map((entry) => 'branch' in entry && entry.branch)).toEqual(['parent'])
})
test('stopped agent-only rows stay hidden, including when starred', () => {
  const data = snapshot()
  Object.assign(data.sessions.worker, { running: false, agent_only: true, kept: true })
  expect(listedRows(browsable(data))).toEqual(['parent'])
})
test('recent own session is listed under Recent after it stops', () => {
  const data = snapshot()
  data.sessions.worker.running = false
  data.sessions.parent.last_activity = Date.now() / 1000
  expect(browsable(data).roots.open).toContain('/project')
  data.sessions.parent.running = false
  const stopped = browsable(data)
  expect(stopped.roots.recent).toContain('/project')
  expect(stopped.groups['/project'].closed).toBe(false)
  expect(stopped.groups['/project'].folds).toMatchObject([{ kind: 'recent', count: 1, open: false, rows: [] }])
  expect(listedRows(stopped)).not.toContain('parent')
})

test('opening a worker list shows running workers first, keeps stopped workers folded, and counts waiting workers', () => {
  const data = snapshot()
  data.sessions.waiting = row('waiting', { parent: 'parent', role: 'worker', status: 'waiting' })
  data.sessions.stopped = row('stopped', {
    parent: 'parent', role: 'worker', running: false, last_activity: Date.now() / 1000,
  })
  data.sessions.worker.status = 'busy'
  data.projects['/project'].sessions.push('waiting', 'stopped')
  const prefs = { ...useStore.getState().prefs, onlyWorking: false }
  const settings = { query: '', prefs, expansion: { workers: { parent: true }, stopped: {} } }
  const expanded = plan(data, settings)
  expect(expanded.groups['/project'].top).toMatchObject([
    { branch: 'parent', count: 3, busy: 1, need: 1, open: true, foldable: true },
    { branch: 'waiting', kid: true, waiting: true, need: 0 },
    { branch: 'worker', kid: true, waiting: false },
    { parent: 'parent', stopped: 1, open: false },
  ])
  expect(listedRows(expanded)).toEqual(['parent', 'waiting', 'worker'])
  expect(listedRows(plan(data, { ...settings, expansion: { ...settings.expansion, stopped: { parent: true } } })))
    .toEqual(['parent', 'waiting', 'worker', 'stopped'])
})

function stoppedSessions(data: Snapshot) {
  const now = Date.now() / 1000
  const rows = [
    row('starred', { kept: true, running: false }),
    row('recent', { last_activity: now, running: false }),
    row('older', { last_activity: now - 7 * 86400, running: false, title: 'Find my older session' }),
    row('archived', { state: 'done', running: false }),
  ]
  for (const s of rows) {
    data.sessions[s.key] = s
    data.projects[s.cwd].sessions.push(s.key)
  }
  return data
}

test('recent, older and archived folds are closed by default and open independently', () => {
  const data = stoppedSessions(snapshot())
  data.sessions.parent.running = false
  data.sessions.worker.running = false
  const settings = browseSettings(data)
  // Browsers upgraded from the combined fold can still have this saved preference.
  Object.assign(settings.prefs, { more: ['/project'] })
  const defaultView = plan(data, settings)
  expect(listedRows(defaultView)).toEqual([])
  expect(defaultView.groups['/project'].folds.map(({ kind, open }) => [kind, open]))
    .toEqual([['recent', false], ['older', false], ['archived', false]])
  function open(...kinds: SessionFold[]) {
    return listedRows(plan(data, { ...settings, prefs: { ...settings.prefs, sessionFolds: { '/project': kinds } } }))
  }
  expect(open('recent')).toEqual(['starred', 'recent'])
  expect(open('older')).toContain('older')
  expect(open('older')).not.toContain('archived')
  expect(open('archived')).toEqual(['archived'])
  expect(open('archived', 'recent')).toEqual(['starred', 'recent', 'archived'])
})

test('running and waiting rows never enter stopped folds, even in archived projects', () => {
  const data = stoppedSessions(snapshot())
  data.sessions.parent.state = 'done'
  data.sessions.recent.status = 'waiting'
  data.projects['/project'].archived = true
  const result = browsable(data)
  expect(result.groups['/project'].closed).toBe(false)
  // The waiting row stays in sight at the top, not in a stopped fold.
  expect(result.groups['/project'].top.map((entry) => 'branch' in entry && entry.branch)).toEqual(
    expect.arrayContaining(['parent', 'recent']))
  expect(result.groups['/project'].folds.flatMap((fold) => fold.keys)).not.toContain('recent')
  expect(result.groups['/project'].folds.find((fold) => fold.kind === 'archived')?.count).toBe(1)
})

test('a selected older or archived session stays visible through every closed session fold', () => {
  const data = stoppedSessions(snapshot())
  for (const s of Object.values(data.sessions)) s.running = false
  const settings = browseSettings(data)
  settings.prefs.allProjects = false
  for (const selected of ['older', 'archived', 'worker']) {
    const result = plan(data, { ...settings, selected })
    expect(result.roots.recent).toContain('/project')
    expect(result.groups['/project'].closed).toBe(false)
    expect(listedRows(result)).toEqual(selected === 'worker' ? ['parent', 'worker'] : [selected])
    expect(result.groups['/project'].folds.some((fold) => fold.open)).toBe(false)
  }
})

test('search and Working show matches independently of project and session folds', () => {
  const data = stoppedSessions(snapshot())
  data.sessions.parent.pending = ['A shell command']
  const settings = browseSettings(data, true)
  const search = plan(data, { ...settings, query: 'Find my older session' })
  expect(listedRows(search)).toEqual(['older'])
  expect(search.groups['/project'].folds).toEqual([])
  const working = plan(data, { ...settings, prefs: { ...settings.prefs, onlyWorking: true } })
  expect(listedRows(working)).toEqual(['parent'])
  expect(working.groups['/project'].folds).toEqual([])
})

test('a worker in another folder counts only in the project of its lead', () => {
  const data = snapshot()
  data.sessions.worker.status = 'busy'
  data.sessions.worker.cwd = '/project/tree'
  const result = plan(data, browseSettings(data, false))
  expect(result.badges['/project']).toMatchObject({ busy: 1, idle: 1 })
  expect(result.badges['/project/tree']).toMatchObject({ busy: 0, idle: 0 })
})

test('a project with a running or selected session collapses and keeps its counts', () => {
  const data = snapshot()
  const result = plan(data, { ...browseSettings(data, true), selected: 'parent' })
  expect(result.roots.open).toEqual(['/project'])
  expect(result.groups['/project'].closed).toBe(true)
  expect(listedRows(result)).toEqual([])
  expect(result.badges['/project'].idle).toBe(2)
})

test('opening a session unfolds its project and those around it, and no other', () => {
  const data = snapshot()
  const projectClosed = { '/project': true, '/project/tree': true, '/projects': true, '/other': true }
  useStore.setState((s) => ({ data, prefs: { ...s.prefs, projectClosed } }))
  reveal(data.sessions.worker)
  expect(useStore.getState().prefs.projectClosed).toEqual({
    '/project': false, '/project/tree': false, '/projects': true, '/other': true,
  })
})

test('open sessions and projects are listed by name and keep their place, closed ones by recency', () => {
  const data = snapshot()
  const rows = (names: [string, Partial<Session>][]) =>
    Object.fromEntries(names.map(([title, fields]) => [title, row(title, { title, state: 'active', ...fields })]))
  data.sessions = rows([
    ['beta', { running: true, started_at: 9, last_activity: 1 }],
    ['Alpha 10', { running: true, started_at: 1, last_activity: 99 }],
    ['alpha 2', { running: true, started_at: 5, last_activity: 5 }],
    ['starred', { running: true, kept: true }],
    ['z closed', { running: false, kept: true, last_activity: 50 }],
    ['a closed', { running: false, kept: true, last_activity: 40 }],
  ])
  const names = () => {
    const group = organize(data, false, '').open[0]
    return [group.top.map((s) => s.title), group.folds.recent.map((s) => s.title)]
  }
  const before = names()
  expect(before).toEqual([['starred', 'alpha 2', 'Alpha 10', 'beta'], ['z closed', 'a closed']])
  Object.assign(data.sessions.beta, { started_at: 999, last_activity: 999, status: 'busy' })
  expect(names()).toEqual(before)

  data.projects = Object.fromEntries(['/w/one', '/w/two', '/w/three', '/w/four'].map((cwd, i) =>
    [cwd, { ...data.projects['/project'], cwd, short: cwd, name: cwd.slice(3), last: i, sessions: [] }]))
  data.order = Object.keys(data.projects)
  data.sessions = {
    two: row('two', { cwd: '/w/two', running: true, last_activity: 900 }),
    one: row('one', { cwd: '/w/one', running: true, last_activity: 1 }),
    three: row('three', { cwd: '/w/three', running: false, kept: true, last_activity: 10 }),
    four: row('four', { cwd: '/w/four', running: false, kept: true, last_activity: 20 }),
  }
  const view = organize(data, false, '')
  expect(view.open.map((g) => g.project.name)).toEqual(['one', 'two'])
  expect(view.recent.map((g) => g.project.name)).toEqual(['four', 'three'])
})

test('the filter finds closed projects by name, also older and nested ones, and leaves open ones alone', () => {
  const data = snapshot()
  const base = data.projects['/project']
  data.projects = Object.fromEntries(([['/w/open', 'Open one'], ['/w/bike', 'Bike shop'], ['/w/bike/site', 'Website'], ['/w/garden', 'Garden'],
    ['/old/bread', 'Sourdough']] as const).map(([cwd, name], i) =>
    [cwd, { ...base, cwd, short: cwd, folder: cwd.split('/').pop()!, name, last: 9 - i, sessions: [], starred: false }]))
  data.order = Object.keys(data.projects)
  const now = Date.now() / 1000
  data.sessions = {
    open: row('open', { cwd: '/w/open', running: true }),
    bike: row('bike', { cwd: '/w/bike', running: false, kept: true, last_activity: now }),
    site: row('site', { cwd: '/w/bike/site', running: false, kept: true, last_activity: now }),
    garden: row('garden', { cwd: '/w/garden', running: false, kept: true, last_activity: now }),
    bread: row('bread', { cwd: '/old/bread', running: false, last_activity: 1 }),
  }
  const prefs = { ...useStore.getState().prefs, allProjects: false, projectClosed: { '/w/bike': true } }
  const view = (projectFilter: string) => {
    const { roots, groups } = plan(data, { query: '', prefs, expansion: { workers: {}, stopped: {} }, projectFilter } as Settings)
    return { open: roots!.open, recent: roots!.recent, rest: roots!.rest, bike: groups['/w/bike'] && [groups['/w/bike'].closed, groups['/w/bike'].children] }
  }
  expect(view('')).toEqual({ open: ['/w/open'], recent: ['/w/bike', '/w/garden'], rest: [], bike: [true, []] })
  expect(view(' GARD ')).toMatchObject({ open: ['/w/open'], recent: ['/w/garden'], rest: [] })
  expect(view('sour')).toMatchObject({ open: ['/w/open'], recent: [], rest: ['/old/bread'] })
  expect(view('website')).toMatchObject({ recent: ['/w/bike'], bike: [false, ['/w/bike/site']] })
  expect(view('nothing')).toMatchObject({ open: ['/w/open'], recent: [], rest: [] })
})

test('folding the recent projects leaves the open ones alone, also when their parent folder is a recent project', () => {
  const data = snapshot()
  const base = data.projects['/project']
  data.projects = Object.fromEntries((['/', '/open', '/bike', '/bike/site'] as const).map((cwd, i) =>
    [cwd, { ...base, cwd, short: cwd, folder: cwd, name: cwd, last: 9 - i, sessions: [], starred: false }]))
  data.order = Object.keys(data.projects)
  const now = Date.now() / 1000
  data.sessions = {
    home: row('home', { cwd: '/', running: false, kept: true, last_activity: now }),
    open: row('open', { cwd: '/open', running: true }),
    bike: row('bike', { cwd: '/bike', running: false, kept: true, last_activity: now }),
    site: row('site', { cwd: '/bike/site', running: false, kept: true, last_activity: now }),
  }
  const { roots } = plan(data, {
    query: '', prefs: { ...useStore.getState().prefs, allProjects: false, projectClosed: { '/bike': true } },
    expansion: { workers: {}, stopped: {} }, projectFilter: '',
  } as Settings)
  expect(roots!.open).toEqual(['/open'])
  expect(roots!.recent).toContain('/')
  expect([...roots!.recentPaths].sort()).toEqual(['/', '/bike', '/bike/site'])
})
