export type SummaryCost = { unpriced_requests?: number } & (
  { usd: number } | { usd: null; tokens: { total: number } }
)
export type Cost = {
  usd: number | null
  tokens: Record<string, number> & { total: number }
  first: number
  last: number
  unpriced_requests?: number
}
export type BranchCost = Cost & { members: { sid: string; cost: Cost | null }[] }
export type Session = {
  key: string
  sid: string
  cwd: string
  original_cwd?: string
  title: string
  name?: string
  cli: string
  kind: string
  state: string
  running: boolean
  status: string
  role: string
  parent: string
  parent_chosen?: boolean
  started_by?: string
  agent_only?: boolean
  agent?: string
  agent_was?: string
  agent_was_owner?: string
  claude_name?: string
  claude_names?: string[]
  named_by?: string
  forked_from?: string
  orig_title?: string
  last_prompt: string
  last_prompt_at: number
  last_activity: number
  last_real?: number | null
  started_at: number
  req_sent: number
  last?: number
  updated?: number
  kept: boolean
  ctx: number
  window: number
  model_name: string
  effort: string
  hold_until: number
  warm_until: number
  last_human_at: number
  stuck_warm?: boolean
  stick_waiting?: boolean
  /** sess's mod runs inside this session: single tasks can be stopped, subagents written to, any message edited. */
  mod?: boolean
  cost: { turn_cold: number; turn_warm: number; cache_read_per_million: number }
  api_cost?: SummaryCost & { current: SummaryCost | null; version: string }
  perm?: string
  pending_model?: string
  pending_effort?: string
  daybreak_availability?: string
  daybreak_enabled?: boolean
  waiting_for?: string
  card?: boolean
  stripped?: boolean
  codex_terminal?: boolean
  job?: string
  model?: string
  pending?: string[]
  in_flight?: boolean
  holders?: number
  bg_state?: string
  sess_hooks?: boolean
  distill_sources?: string[]
  draft_sources?: string[]
  box_saved?: { text: string; at: number }
  outbox?: import('./delivery').RecordItem[]
  lineage?: string
}
export type Project = {
  cwd: string
  short: string
  name: string
  folder: string
  last: number
  starred?: boolean
  archived?: boolean
  api_cost?: SummaryCost
  sessions: string[]
}
export type Meter = {
  week: number | null
  resets: number
  reset_credits?: number
  next_credit_expires?: number
}
export type Snapshot = {
  sessions: Record<string, Session>
  projects: Record<string, Project>
  order: string[]
  usage: Record<string, Meter | null>
  dialogs: Dialog[]
  warnings: string[]
  usage_period?: boolean
  codex: boolean
  codex_models: Model[]
  plan_value?: { ratio: number; week: number } | null
  new_session_permission?: string
  setup_done?: boolean
  totals: { running: number }
  now: number
  days: number
}
export type Delta<T> = Record<string, { [K in keyof T]?: T[K] | null } | null>
export type Patch = Partial<Omit<Snapshot, 'sessions' | 'projects'>> & {
  sessions?: Delta<Session>
  projects?: Delta<Project>
}
export type Timed = { started?: number; ended?: number }
export type Agent = Timed & {
  id: string
  label: string
  type: string
  phase?: string
  description?: string
  tokens: number
  finished: boolean
  action?: string
  waiting?: number
  model?: string
  updated?: number
  error?: boolean
}
export type Workflow = Timed & {
  id: string
  name: string
  agents: Agent[]
  tokens: number
  finished: number
  total: number
  phases: { name: string; finished: number; total: number }[]
}
export type Todo = { id?: string; subject: string; activeForm?: string; status?: string }
export type Activity = {
  plan?: import('./PlanCard').ReviewPlan | null
  todos?: Todo[]
  status?: string
  turn?: number
  turn_ended?: boolean
  in_flight?: boolean
  agents?: Agent[]
  tasks?: (Timed & { id?: string; name: string; due?: number })[]
  workflows?: Workflow[]
  background_tasks?: number
}
export type ImageRef = { pos: number; i: number; j?: number; path?: string }
export type Row = {
  api_error?: boolean
  k: string
  pos: number
  ts: string | number
  text: string
  summary?: string
  id?: string
  name?: string
  input?: string
  error?: boolean
  status?: string
  args?: string
  source?: string
  images?: ImageRef[] | number
  image_refs?: ImageRef[]
  times?: Array<string | number>
  stops?: number
}
export type Transcript = {
  rows: Row[]
  start: number | string | null
  end: number | string | null
  replace?: boolean
  activity?: Activity
  error?: string
  distill_history?: import('./Distill').History[]
}
export type Conversation = Transcript & { generation: number; earlier?: boolean; earlierError?: string }
export type Model = {
  id: string
  displayName: string
  isDefault?: boolean
  supportedReasoningEfforts: string[]
  defaultReasoningEffort?: string
  daybreakAvailability?: string
}
export type Field = {
  key: string
  title: string
  description?: string
  type: string
  format?: string
  required?: boolean
  default?: unknown
  choices?: { title: string; value: unknown }[]
  minimum?: number
  maximum?: number
  minLength?: number
  maxLength?: number
  minItems?: number
  maxItems?: number
}
export type Question = {
  id: string
  header: string
  question: string
  multiSelect?: boolean
  isOther?: boolean
  options?: { label: string; description?: string }[]
}
export type Dialog = {
  id: string
  sid: string
  tool: string
  mode: string
  input: {
    server?: string
    message?: string
    url?: string
    mode?: string
    fields?: Field[]
    schema?: unknown
    questions?: Question[]
    description?: string
    command?: string | string[]
    reason?: string
    networkApprovalContext?: { host: string; protocol?: string }
    cwd?: string
    grantRoot?: string
    availableDecisions?: string[]
    plan?: string
    file_path?: string
  }
}
