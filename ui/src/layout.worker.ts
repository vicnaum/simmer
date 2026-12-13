import { changes, plan, headerStats, type SidebarPlan, type Settings } from './plan'
import { rank, type LayoutInput } from './layout'
import { syncTime } from './format'

export type Work = {
  settings: Settings
  now: number
  sessions: LayoutInput['sessions']
  removed: string[]
  projects?: LayoutInput['projects']
  removedProjects?: string[]
  dialogs?: LayoutInput['dialogs']
  order?: string[]
  revision: number
}
const input: LayoutInput = { projects: {}, sessions: {}, order: [], dialogs: [] }
let previous: SidebarPlan = { groups: {}, badges: {} }
let parents: Map<string, string | undefined> | undefined,
  homes = new Map<string, string>(),
  previousSettings = '',
  minute = -1
function regroup(data: Work) {
  const { query, order } = data.settings
  const settings = JSON.stringify(data.settings)
  // Refresh time-based cutoffs on the first update in each minute.
  const bucket = Math.floor(data.now / 60)
  const changed = settings !== previousSettings || minute !== bucket
  previousSettings = settings
  minute = bucket
  if (changed || order || data.dialogs || data.removed.length || data.removedProjects?.length) return true
  const searching = !!query.trim()
  const score = (r: LayoutInput['sessions'][string]) => rank(r, searching)
  for (const [key, row] of Object.entries(data.sessions)) {
    if (!input.sessions[key] || score(row) !== score(input.sessions[key])) return true
  }
  const projectScore = (p: LayoutInput['projects'][string]) =>
    JSON.stringify([
      p.short,
      p.starred,
      p.archived,
      searching && p.folder,
      searching && p.name,
      p.last,
      p.sessions,
    ])
  for (const [path, p] of Object.entries(data.projects || {})) {
    if (!input.projects[path] || projectScore(p) !== projectScore(input.projects[path])) return true
  }
  return false
}
self.onmessage = ({ data }: MessageEvent<Work>) => {
  syncTime(data.now)
  const rebuild = regroup(data)
  for (const key of data.removed) delete input.sessions[key]
  Object.assign(input.sessions, data.sessions)
  for (const key of data.removedProjects || []) delete input.projects[key]
  Object.assign(input.projects, data.projects)
  if (data.order) input.order = data.order
  if (data.dialogs) input.dialogs = data.dialogs
  let next: SidebarPlan
  if (rebuild || !parents) {
    const tree = plan(input, data.settings)
    parents = tree.parents
    homes = tree.homes
    next = tree
  } else next = { ...previous, badges: headerStats(input, parents, homes) }
  const delta = changes(previous, next)
  previous = next
  self.postMessage({ revision: data.revision, delta })
}
