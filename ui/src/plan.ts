import { organize, sessionFoldNames, stuck, type Group, type LayoutInput, type Order, type SessionFold } from './layout'
import type { Preferences } from './store'
import { now } from './format'

type Row = LayoutInput['sessions'][string]
export type Expansion = { workers: Record<string, boolean>; stopped: Record<string, boolean> }
export type Settings = { query: string; prefs: Preferences; expansion: Expansion; order?: Order; selected?: string; projectFilter?: string }
export type Entry =
  | {
      branch: string
      kid: boolean
      waiting: boolean
      count: number
      busy: number
      need: number
      failed: number
      open: boolean
      foldable: boolean
      flat?: boolean
    }
  | { parent: string; stopped: number; open: boolean }
type Badge = { last: number; failed: number; need: number; busy: number; idle: number; times: string }
type Section = {
  path: string
  closed: boolean
  sub: boolean
  shown: number
  folded: number
  children: string[]
  top: Entry[]
  folds: { kind: SessionFold; count: number; open: boolean; rows: Entry[]; keys: string[] }[]
  /** Sessions listed directly in this project and its sub-projects, not workers under a lead (for the unread glow). */
  own: string[]
}
type Roots = {
  needs: Entry[]
  open: string[]
  recent: string[]
  /** the projects under Recent projects, with their sub-projects */
  recentPaths: string[]
  rest: string[]
  restCount: number
  allProjects: boolean
  searching: boolean
  /** What the list of closed projects is narrowed to, if anything. */
  filter: string
}
export type SidebarPlan = { roots?: Roots; groups: Record<string, Section>; badges: Record<string, Badge> }

export function headerStats(data: LayoutInput, parents: Map<string, string | undefined>, homes = new Map<string, string>()) {
  const keys = new Map([...parents.keys()].map((path) => [path, data.projects[path].sessions.filter((key) => !homes.has(key))]))
  for (const [key, path] of homes) keys.get(path)?.push(key)
  const badges: SidebarPlan['badges'] = {}
  const waiting = new Set(data.dialogs.map((d) => d.sid))
  const time = now()
  for (const path of parents.keys()) {
    const p = data.projects[path]
    let last = p.last || 0,
      need = 0,
      failed = 0,
      busy = 0,
      idle = 0
    const warm: number[] = []
    for (const key of keys.get(path)!) {
      const row = data.sessions[key]
      if (!row) continue
      const needs = row.status === 'waiting' || waiting.has(row.sid)
      if (needs) need++
      else if (stuck(row)) failed++
      if (row.status === 'busy') busy++
      else if (row.running && !needs) idle++
      if (row.warm_until > time) warm.push(row.warm_until)
      last = Math.max(last, row.last_activity || 0)
    }
    for (let parent: string | undefined = path; parent; parent = parents.get(parent)) {
      const badge = (badges[parent] ??= { last: 0, failed: 0, need: 0, busy: 0, idle: 0, times: '' })
      badge.last = Math.max(badge.last, last)
      badge.need += need
      badge.failed += failed
      badge.busy += busy
      badge.idle += idle
      if (warm.length) badge.times += (badge.times ? ',' : '') + warm.join(',')
    }
  }
  return badges
}

export function plan(data: LayoutInput, { prefs, query, expansion, order, selected, projectFilter }: Settings) {
  const view = organize(data, prefs.onlyWorking, query, order, selected)
  const { searching, filtering, kids, needsYou, familyLive, selectedFamily, parents, homes } = view
  const groups: SidebarPlan['groups'] = {}
  const badges = headerStats(data, parents, homes)
  const counts = new Map<string, { size: number; busy: number; need: number; failed: number }>()
  function family(s: Row) {
    const cached = counts.get(s.key)
    if (cached) return cached
    const info = { size: 1, busy: Number(s.status === 'busy'), need: Number(needsYou(s)), failed: Number(stuck(s)) }
    for (const child of kids.get(s.key) || []) {
      const sub = family(child)
      info.size += sub.size
      info.busy += sub.busy
      info.need += sub.need
      info.failed += sub.failed
    }
    counts.set(s.key, info)
    return info
  }
  function append(entries: Entry[], s: Row, kid = false, selectionOnly = false) {
    const children = kids.get(s.key) || []
    const { size, busy, need, failed } = family(s)
    const open = !selectionOnly && (searching || (expansion.workers[s.key] ?? filtering))
    entries.push({
      branch: s.key,
      kid,
      waiting: needsYou(s),
      count: size - 1,
      busy: busy - Number(s.status === 'busy'),
      need: need - Number(needsYou(s)),
      failed: failed - Number(stuck(s)),
      open,
      foldable: children.length > 0 && !searching,
    })
    if (!open) {
      for (const child of children)
        if (selectedFamily.has(child.key)) append(entries, child, true, selectionOnly)
      return
    }
    const listed = (child: Row) => needsYou(child) || familyLive(child)
    const live = children.filter(listed).sort((a, b) => Number(needsYou(b)) - Number(needsYou(a)))
    for (const child of live) append(entries, child, true)
    const stopped = children.filter((child) => !listed(child))
    if (searching) {
      for (const child of stopped) append(entries, child, true)
    } else if (stopped.length) {
      const shown = !!expansion.stopped[s.key]
      entries.push({ parent: s.key, stopped: stopped.length, open: shown })
      for (const child of stopped)
        if (shown || selectedFamily.has(child.key)) append(entries, child, true, !shown)
    }
  }
  const ownKeys = (g: Group): string[] => [
    ...g.top.map((r) => r.key),
    ...sessionFoldNames.flatMap((kind) => g.folds[kind].map((r) => r.key)),
    ...g.children.flatMap(ownKeys),
  ]
  // Finds a project that isn't open by its name or folder, also among the older ones.
  const filter = searching || filtering ? '' : (projectFilter || '').trim().toLowerCase()
  const closedRoots = new Set([...view.recent, ...view.rest])
  const inside = new Set<Group>()
  const mark = (p: Group) => { inside.add(p); p.children.forEach(mark) }
  if (filter) closedRoots.forEach(mark)
  const below = (p: Group) => inside.has(p)
  const named = (p: Group) => [p.project.name, p.project.folder, p.project.short].some((x) => x?.toLowerCase().includes(filter))
  const found = (p: Group): boolean => named(p) || p.children.some(found)
  function project(p: Group, sub = false): string {
    const path = p.project.cwd
    // With a filter, a match inside a folded project has to show.
    const closed = !searching && !filtering && !!prefs.projectClosed[path] && !(filter && p.children.some(found))
    const openFolds = prefs.sessionFolds?.[path] || []
    const folds: Section['folds'] = []
    const group: Section = {
      path,
      closed,
      sub,
      shown: p.top.length,
      folded: sessionFoldNames.reduce((total, kind) => total + p.folds[kind].length, 0),
      children: closed ? [] : p.children.filter((c) => !filter || !below(p) || named(p) || found(c)).map((c) => project(c, true)),
      top: [],
      folds,
      own: ownKeys(p),
    }
    groups[path] = group
    if (!closed) for (const row of p.top) append(group.top, row)
    if (!searching && !filtering) {
      for (const kind of sessionFoldNames) {
        const bucket = p.folds[kind]
        if (!bucket.length) continue
        const open = openFolds.includes(kind)
        const rows: Entry[] = []
        if (!closed) {
          for (const row of bucket) {
            if (!open && !selectedFamily.has(row.key)) continue
            append(rows, row, false, !open)
            group.shown++
          }
        }
        folds.push({ kind, count: bucket.length, open, rows, keys: bucket.map((r) => r.key) })
      }
    }
    return path
  }
  const needs = view.needsRows.map((s): Entry => ({
    branch: s.key, kid: false, waiting: true, count: 0, busy: 0, need: 0, failed: 0, open: false, flat: true, foldable: false,
  }))
  const open = view.open.map((p) => project(p))
  const recent = view.recent.filter((p) => !filter || found(p)).map((p) => project(p))
  const rest = (filter ? view.rest.filter(found) : prefs.allProjects ? view.rest : []).map((p) => project(p))
  // Every project shown there, by where it is listed: a parent folder such as ~ can also contain the open ones above.
  const listed = new Set([...recent, ...rest])
  const paths = (p: Group): string[] => [p.project.cwd, ...p.children.flatMap(paths)]
  const recentPaths = [...view.recent, ...view.rest].filter((p) => listed.has(p.project.cwd)).flatMap(paths)
  return {
    groups,
    badges,
    parents,
    homes,
    roots: { needs, open, recent, rest, recentPaths, restCount: view.restCount, allProjects: prefs.allProjects, searching, filter },
  }
}

type Changes<T> = Record<string, T | null>
export type PlanDelta = { roots?: Roots; groups: Changes<Section>; badges: Changes<Badge> }
function diff<T>(before: Record<string, T>, after: Record<string, T>) {
  const result: Changes<T> = {}
  if (before === after) return result
  for (const key of Object.keys(before)) if (!after[key]) result[key] = null
  for (const [key, value] of Object.entries(after))
    if (JSON.stringify(before[key]) !== JSON.stringify(value)) result[key] = value
  return result
}
export function changes(before: SidebarPlan, after: SidebarPlan): PlanDelta {
  return {
    roots: JSON.stringify(before.roots) === JSON.stringify(after.roots) ? undefined : after.roots,
    groups: diff(before.groups, after.groups),
    badges: diff(before.badges, after.badges),
  }
}
function revised<T>(old: Record<string, T>, delta: Changes<T>) {
  if (!Object.keys(delta).length) return old
  const next = { ...old }
  for (const [key, value] of Object.entries(delta)) {
    if (value === null) delete next[key]
    else next[key] = value
  }
  return next
}
export function updatePlan(old: SidebarPlan, delta: PlanDelta): SidebarPlan {
  return {
    roots: delta.roots ?? old.roots,
    groups: revised(old.groups, delta.groups),
    badges: revised(old.badges, delta.badges),
  }
}
