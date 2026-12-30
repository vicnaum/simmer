/** API dollars per payer: claude, claude-b, claude-c … and codex. */
export type PriceSplit = Partial<Record<string, number>>
export type SummaryCost = { usd_by_provider?: PriceSplit | null; unpriced_requests?: number } & (
  { usd: number } | { usd: null; tokens: { total: number } }
)
export type Cost = {
  usd_by_provider?: PriceSplit | null
  usd: number | null
  tokens: Record<string, number> & { total: number }
  first: number
  last: number
  unpriced_requests?: number
}
export type BranchCost = Cost & { members: { sid: string; cost: Cost | null }[] }
export type Session = {
  /** the letter of its Claude account: a is the first one */
  account?: string
  account_history?: { sid: string; title: string; account: string; target: string; at: number }[]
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
  /** Set only with proof that the active session received the report rule. */
  attention?: { rule: number; answer: number; work: number }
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
  /** an error ended its latest turn and nothing happened since: it can't go on by itself */
  failed?: 'context' | 'limit' | 'login' | 'flagged' | 'error' | null
  failed_text?: string | null
  /** Claude's safeguards moved it to another model, and it is still there */
  /** account: another Claude account that is in Anthropic's security program, when this one is not */
  downgraded?: { from: string; to: string; category?: string; at?: string; account?: string } | null
  card?: boolean
  stripped?: boolean
  codex_terminal?: boolean
  job?: string
  model?: string
  pending?: string[]
  in_flight?: boolean
  holders?: number
  /** live copies of this lineage that hold the same agent-chat name: close the older ones */
  twins?: { name: string; keep: string; older: string[] }
  /** a slim an agent asked for (sess slim), waiting for this session's turn to end */
  agent_slim?: { by: string; mode: string; state: string; reason?: string; auto?: boolean }
  bg_state?: string
  sess_hooks?: boolean
  distill_sources?: string[]
  draft_sources?: string[]
  box_saved?: { text: string; at: number }
  outbox?: import('./delivery').RecordItem[]
  /** what its agent wants to know from you, open and settled */
  asks?: import('./questions').Ask[] | null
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
  five_hour?: number | null
  five_resets?: number | null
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
  /** agent sessions get a slim queued at 90% of their window (server setting) */
  auto_slim?: boolean
  codex_models: Model[]
  plan_value?: Record<string, { ratio: number; week: number } | null> | null
  new_session_permission?: string
  setup_done?: boolean
  /** what a new session starts on: a Claude account's letter or "codex" */
  new_session_agent?: string
  /** where quick sessions live */
  quick_folder?: string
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
  /** the text cut at its question blocks, when it has any */
  parts?: (string | import('./questions').AskText | { kind?: import('./questions').Kind; id: string; done: true })[]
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
