import { now } from './format'
import type { Snapshot, Session, Project } from './types'

// The grouping worker only receives fields used to search, rank or group a row.
export const groupFields = [
  'key',
  'cwd',
  'title',
  'sid',
  'running',
  'agent_only',
  'status',
  'kept',
  'role',
  'parent',
  'original_cwd',
  'state',
  'last',
  'updated',
  'last_activity',
  'last_prompt_at',
  'started_at',
  'req_sent',
  'warm_until',
  'pending',
  'failed', 'downgraded',
] as const
export const searchFields = ['name', 'agent', 'agent_was', 'last_prompt', 'claude_name'] as const
export type LayoutSession = Pick<Session, (typeof groupFields)[number]> &
  Partial<Pick<Session, (typeof searchFields)[number]>>
type LayoutProject = Omit<Project, 'api_cost'>
export type LayoutInput = {
  sessions: Record<string, LayoutSession>
  projects: Record<string, LayoutProject>
  order: string[]
  dialogs: Pick<Snapshot['dialogs'][number], 'sid' | 'id'>[]
}

/** Doing something now: a turn, shell, subagent, or another background task. */
export const working = (s: Pick<LayoutSession, 'running' | 'status' | 'pending'>) =>
  !!s.running && (s.status === 'busy' || s.status === 'shell' || !!s.pending?.length)

/** Worth a red flag: moved to a weaker model, or stopped by an error while running or a session of the user's (closed
 * workers are just over). */
export const stuck = (s: Pick<LayoutSession, 'failed' | 'downgraded' | 'running' | 'agent_only' | 'role' | 'state' | 'status'>) =>
  s.state !== 'done' &&
  ((!!s.downgraded && !!s.running) ||
    (!!s.failed && s.status !== 'busy' && (!!s.running || (s.agent_only === false && s.role !== 'worker'))))

export type Order = {
  projects: Map<string, number>
  rows: Map<string, number>
  recent: Set<string>
  open: Set<string>
}

export const sessionFoldNames = ['recent', 'older', 'archived'] as const
export type SessionFold = (typeof sessionFoldNames)[number]

export type Group = {
  project: LayoutProject
  children: Group[]
  top: LayoutSession[]
  folds: Record<SessionFold, LayoutSession[]>
  live: boolean
  featured: boolean
  selected: boolean
  last: number
}

/** By name as a person reads it: no case, "2" before "10". */
const { compare: byName } = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })

function activity(s: LayoutSession) {
  return s.last_activity || s.last || s.updated || s.req_sent || s.started_at || 0
}

export function organize(data: LayoutInput, onlyWorking: boolean, query: string, order?: Order, selected?: string) {
  const q = query.trim().toLowerCase()
  const searching = !!q
  const filtering = onlyWorking && !searching
  const waiting = new Set(data.dialogs.map((d) => d.sid))
  const needsYou = (s: LayoutSession) => s.status === 'waiting' || waiting.has(s.sid)
  const time = now()
  const cutoff = time - 3 * 86400
  const yesterday = new Date(time * 1000)
  yesterday.setHours(0, 0, 0, 0)
  yesterday.setDate(yesterday.getDate() - 1)
  const recentCut = yesterday.getTime() / 1000
  const starred = (s: LayoutSession) => s.state !== 'done' && !!s.kept
  const recent = (s: LayoutSession) =>
    s.state !== 'done' && !s.agent_only && s.role !== 'worker' && activity(s) >= recentCut
  const matches = (s: LayoutSession) => {
    const p = data.projects[s.cwd]
    return [
      s.title, s.name, s.agent && '@' + s.agent, s.agent_was && '@' + s.agent_was,
      s.claude_name, s.last_prompt, s.cwd, s.sid, s.key, p?.name, p?.folder,
    ].some((value) => value?.toLowerCase().includes(q))
  }

  const groups = new Map<string, Group>()
  for (const path of new Set([...data.order, ...Object.keys(data.projects)])) {
    const project = data.projects[path]
    if (!project) continue
    groups.set(path, {
      project, children: [], top: [], folds: { recent: [], older: [], archived: [] },
      live: false, last: project.last || 0, featured: !searching && !filtering && !!project.starred,
      selected: false,
    })
  }
  const parents = new Map<string, string | undefined>()
  const folders = new Map<string, string>()
  for (const { project: { cwd, short } } of groups.values()) {
    if (!['/', '~', '~/github'].includes(short) && !short.startsWith('/private/tmp'))
      folders.set(cwd.replace(/\/$/, ''), cwd)
  }
  for (const path of groups.keys()) {
    let candidate = path.replace(/\/$/, '')
    let parent
    while (candidate.includes('/')) {
      candidate = candidate.slice(0, candidate.lastIndexOf('/'))
      parent = folders.get(candidate)
      if (parent) break
    }
    parents.set(path, parent)
  }

  const all = Object.values(data.sessions)
  const needsRows: LayoutSession[] = []
  const included = new Set<string>()
  const parentOf = (s: LayoutSession) => {
    if (s.role !== 'worker') return
    // Under its lead also while that one sleeps or is archived: alone it would look like a session of the user's.
    const parent = data.sessions[s.parent]
    if (!parent || !groups.has(parent.cwd)) return
    // But a running session the user talks to, or a starred one, is never folded away under an archived one.
    if (parent.state === 'done' && !parent.running && (s.running && s.agent_only === false || starred(s))) return
    const inside = s.cwd === parent.cwd || s.cwd.startsWith(parent.cwd.replace(/\/$/, '') + '/')
    const moved = (r: LayoutSession) => r.original_cwd && r.original_cwd !== r.cwd
    if (inside || (!moved(s) && !moved(parent))) return parent
  }
  const homes = new Map<string, string>()
  const homeOf = (s: LayoutSession) => {
    const seen = new Set<string>()
    for (let parent = parentOf(s); parent && !seen.has(s.key); parent = parentOf(s)) {
      seen.add(s.key)
      s = parent
    }
    return s.cwd
  }
  const familyParent = new Map<string, LayoutSession>()
  for (const s of all) {
    if (s.agent_only && !s.running && !needsYou(s) && !searching && s.key !== selected) continue
    if (searching ? !matches(s) : filtering && !working(s) && !needsYou(s)) continue
    const p = groups.get(s.cwd)
    if (!p) continue
    // A worker listed under its lead in another folder counts there, not in its own folder.
    const home = homeOf(s)
    if (home === s.cwd) {
      p.live ||= s.running
      p.selected ||= s.key === selected
      p.featured ||= searching || filtering || s.running || starred(s) || recent(s) || p.selected
    } else homes.set(s.key, home)
    const shown = groups.get(home) || p
    shown.last = Math.max(shown.last, activity(s))
    // A session waiting for an answer stays in its place (no separate "Needs you" list); its badge pulses.
    if (included.has(s.key)) continue
    included.add(s.key)
    const chain = new Set([s.key])
    for (let child = s, parent = parentOf(child); parent; child = parent, parent = parentOf(child)) {
      if (chain.has(parent.key)) {
        familyParent.delete(child.key)
        break
      }
      familyParent.set(child.key, parent)
      if (included.has(parent.key)) break
      chain.add(parent.key)
      included.add(parent.key)
    }
  }

  const kids = new Map<string, LayoutSession[]>()
  // What is open stays where it is, by name: a start, a wake or an answer must not move it. Closed ones go by recency.
  function rowSort(a: LayoutSession, b: LayoutSession) {
    const live = familyLive(a)
    const before = order?.rows.get(a.key) ?? Infinity
    const after = order?.rows.get(b.key) ?? Infinity
    return (before === after ? 0 : before - after) ||
      Number(familyLive(b)) - Number(live) ||
      Number(starred(b)) - Number(starred(a)) ||
      (live ? byName(a.title || '', b.title || '') : activity(b) - activity(a)) ||
      a.key.localeCompare(b.key)
  }
  for (const key of included) {
    const parent = familyParent.get(key)
    if (!parent) continue
    const siblings = kids.get(parent.key) || []
    siblings.push(data.sessions[key])
    kids.set(parent.key, siblings)
  }
  const liveFamily = new Map<string, boolean>()
  const frontFamily = new Map<string, boolean>()
  function familyFront(s: LayoutSession): boolean {
    if (frontFamily.has(s.key)) return frontFamily.get(s.key)!
    const front = s.state !== 'done' && (starred(s) || Math.max(activity(s), s.last_prompt_at || 0) >= cutoff)
    const result = front || (kids.get(s.key) || []).some(familyFront)
    frontFamily.set(s.key, result)
    return result
  }
  function familyLive(s: LayoutSession): boolean {
    if (liveFamily.has(s.key)) return liveFamily.get(s.key)!
    // A malformed relation must never hide an otherwise visible row.
    liveFamily.set(s.key, s.running || needsYou(s))
    // A session waiting for an answer is never folded away: with no "Needs you" list, it stays in sight.
    const live = s.running || needsYou(s) || (kids.get(s.key) || []).some(familyLive)
    liveFamily.set(s.key, live)
    return live
  }
  needsRows.sort(rowSort)
  for (const siblings of kids.values()) siblings.sort(rowSort)
  const selectedFamily = new Set<string>()
  for (let key = selected; key && included.has(key) && !selectedFamily.has(key); key = familyParent.get(key)?.key)
    selectedFamily.add(key)
  for (const key of included) {
    const s = data.sessions[key]
    if (familyParent.has(s.key)) continue
    const p = groups.get(s.cwd)
    if (!p) continue
    const live = familyLive(s)
    p.live ||= live
    p.selected ||= selectedFamily.has(s.key)
    p.featured ||= searching || filtering || live || p.selected
    if (searching || filtering || live) p.top.push(s)
    else if (s.state === 'done') p.folds.archived.push(s)
    else if (familyFront(s)) p.folds.recent.push(s)
    else p.folds.older.push(s)
  }

  const byDepth = [...groups.keys()].sort((a, b) => b.length - a.length)
  for (const path of byDepth) {
    const p = groups.get(path)!
    const parent = groups.get(parents.get(path) || '')
    if (!parent) continue
    parent.live ||= p.live
    parent.featured ||= p.featured
    parent.selected ||= p.selected
    parent.last = Math.max(parent.last, p.last)
  }
  const open: Group[] = [], recentProjects: Group[] = [], rest: Group[] = []
  let restCount = 0
  for (const [path, p] of groups) {
    const parent = groups.get(parents.get(path) || '')
    p.top.sort(rowSort)
    p.folds.recent.sort(rowSort)
    p.folds.older.sort(rowSort)
    p.folds.archived.sort(rowSort)
    if (!p.featured && (searching || filtering)) continue
    if (!p.featured) restCount++
    if (parent && p.featured === parent.featured) parent.children.push(p)
    else if (!p.featured && !searching && !filtering) rest.push(p)
    else if (order?.open.has(path) || (p.live && !order?.recent.has(path))) open.push(p)
    else recentProjects.push(p)
  }

  const projectSort = (a: Group, b: Group) => {
    const x = order?.projects.get(a.project.cwd) ?? Infinity
    const y = order?.projects.get(b.project.cwd) ?? Infinity
    return (x === y ? 0 : x - y) || Number(b.live) - Number(a.live) ||
      (a.live ? byName(a.project.name || '', b.project.name || '') : b.last - a.last) || a.project.cwd.localeCompare(b.project.cwd)
  }
  // With search and the working toggle, all selected rows belong to the same list.
  if (searching || filtering) open.push(...recentProjects.splice(0))
  open.sort(projectSort)
  recentProjects.sort(projectSort)
  rest.sort(projectSort)
  for (const p of groups.values()) p.children.sort(projectSort)
  return { open, recent: recentProjects, rest, restCount, needsRows, kids, needsYou, familyLive, selectedFamily, parents, homes, searching, filtering }
}

export function rank(row: LayoutSession, searching: boolean) {
  return JSON.stringify([
    row.cwd, row.sid, row.original_cwd, row.running, row.agent_only, row.status,
    working(row), row.failed, !!row.downgraded, row.kept, row.role, row.parent, row.state,
    row.title, row.running ? 0 : activity(row),
    row.running ? 0 : row.last_prompt_at,
    searching && searchFields.map((field) => row[field]),
  ])
}
