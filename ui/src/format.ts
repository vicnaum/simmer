import type { Cost, BranchCost, SummaryCost, Session, PriceSplit } from './types'
let skew = 0
export function syncTime(server: number) {
  skew = server - Date.now() / 1000
}
export const now = () => Date.now() / 1000 + skew
const k = (n: number) => (n >= 1e6 ? (n / 1e6).toFixed(2) + 'M' : Math.round((n || 0) / 1000) + 'k')
type Account = NonNullable<Session['account']>
/** The account behind a usage provider (claude, claude-b …). Codex counts at the first account's value. */
export const accountOf = (provider: string) => (provider.startsWith('claude-') ? provider.slice(7) : 'a')
export const providerOf = (account: Account) => (account === 'a' ? 'claude' : 'claude-' + account)
/** All Claude accounts, the first one first. The server lists a meter for each. */
export const accountsOf = (usage?: Record<string, unknown> | null) =>
  Object.keys(usage ?? {}).filter((p) => p.startsWith('claude')).map(accountOf).sort()
/** Usage names: Claude, Claude B, Claude C … */
export const providerName = (provider: string) =>
  provider === 'codex' ? 'Codex' : provider === 'claude' ? 'Claude' : 'Claude ' + accountOf(provider).toUpperCase()
type PlanValue = { ratio: number; week: number }
// What usage really costs the user, for each Claude account: the price of its plan against the API price of one full
// week, measured by the server (plan_value.py). Until a full week has been measured for an account its ratio is 1
// and its prices are API prices. Codex is shown at the first account's value.
// Prices sent back to the server (cold and slim quotes) stay in API dollars: convert only for display.
let PLANS: Partial<Record<Account, PlanValue | null>> = {}
export function setPlanValues(values?: Partial<Record<Account, PlanValue | null>> | null) {
  PLANS = values ?? {}
}
const ratio = (account: Account) => PLANS[account]?.ratio ?? 1
/** The plan's price for one week, or null while it is unknown. */
export const planWeek = (account: Account) => PLANS[account]?.week ?? null

// Historical costs follow the payer even after a switch.
type Pricing = Account | PriceSplit
function valueOf(api: number, pricing: Pricing) {
  if (typeof pricing === 'string') return api / ratio(pricing)
  return Object.entries(pricing).reduce((sum, [provider, api]) => sum + (api || 0) / ratio(accountOf(provider)), 0)
}
function usd(api: number, pricing: Pricing = 'a') {
  return displayValue(valueOf(api, pricing))
}
function displayValue(x: number) {
  if (x >= 0.0995) return apiDollars.format(x)
  if (x > 0 && x < 0.0005) return '<0.1¢'
  return (x * 100).toFixed(1) + '¢'
}
export function warmPerDay(s: Pick<Session, 'ctx' | 'cost'>) {
  return ((s.ctx || 0) * (s.cost?.cache_read_per_million || 0) * 32) / 1e6
}
function apiNote(api: number, pricing: Pricing = 'a') {
  const payers = typeof pricing === 'string' ? [pricing]
    : [...new Set(Object.keys(pricing).filter((provider) => pricing[provider]).map(accountOf))]
  if (payers.length > 1) return payers.some((account) => PLANS[account]) ? `At API prices: ${apiDollars.format(api)} (mixed)` : 'At API prices'
  const plan = PLANS[payers[0] ?? 'a']
  return plan ? `At API prices: ${apiDollars.format(api)} (${Math.round(plan.ratio)}× the subscription value)` : 'At API prices'
}
// The server words some cold-start questions itself, with an API price in them.
const subPrices = (text: string, account: Account = 'a') => text.replace(/≈\$([\d.]+)/g, (_, n) => '≈' + usd(Number(n), account))
const apiDollars = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

const compactTokens = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 0 })
const apiCostDate = new Intl.DateTimeFormat(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
export function sessionTotal(rows: Pick<Session, 'api_cost' | 'account'>[]) {
  let api = 0, priced = 0
  const split: PriceSplit = {}
  for (const { api_cost: cost, account } of rows) {
    if (cost?.usd == null) continue
    priced++
    api += cost.usd
    const parts: PriceSplit = cost.usd_by_provider ?? { [providerOf(account || 'a')]: cost.usd }
    for (const [key, usd] of Object.entries(parts)) split[key] = (split[key] || 0) + (usd || 0)
  }
  return priced ? `Recorded branch costs · ${usd(api, split)}\n${apiNote(api, split)}` : undefined
}
function apiCostLabel(cost: SummaryCost | Cost | null, compact = false, account: Account = 'a') {
  if (!cost) return 'No recorded usage'
  if (cost.usd == null) return compact ? `${compactTokens.format(cost.tokens.total)} tok` : 'no price'
  const value = valueOf(cost.usd, cost.usd_by_provider ?? account)
  return compact && value >= 100 ? `$${Math.round(value).toLocaleString('en-US')}` : displayValue(value)
}
function apiCostLine(label: string, cost: SummaryCost | Cost | null, account: Account = 'a') {
  let text = `${label} · ${apiCostLabel(cost, false, account)}`
  if (cost && cost.usd == null) text += ` · ${cost.tokens.total.toLocaleString()} tokens`
  else if (cost?.unpriced_requests) text += ` · ${cost.unpriced_requests.toLocaleString()} requests with no price`
  return text
}
function apiCostTip(label: string, cost: Cost | null) {
  if (!cost) return apiCostLine(label, cost)
  const { input, cache_5m, cache_1h, cache_unsplit, cache_read, output, thinking } = cost.tokens
  const count = (n: number) => n.toLocaleString()
  const tokens = `${count(input)} input · ${count(cache_read)} cache read · ${count(output)} output`
  const writes = `${count(cache_5m)} 5m · ${count(cache_1h)} 1h · ${count(cache_unsplit)} unspecified cache write`
  return [
    apiCostLine(label, cost),
    ...(cost.usd == null ? [] : [apiNote(cost.usd, cost.usd_by_provider ?? 'a')]),
    tokens,
    writes,
    ...(thinking == null ? [] : [`${count(thinking)} thinking tokens (within output)`]),
  ].join('\n')
}
function branchCostTip(cost: BranchCost, current: string) {
  const members = cost.members.map(({ sid, cost: part }) => {
    const label = sid.replace(/^codex:/, '').slice(0, 8) + (sid === current ? ' (current)' : '')
    if (!part) return apiCostLine(label, part)
    const first = apiCostDate.format(part.first * 1000),
      last = apiCostDate.format(part.last * 1000)
    return `${apiCostLine(label, part)} · ${first === last ? first : `${first} - ${last}`}`
  })
  return [apiCostTip('Branch total', cost), '', ...members].join('\n')
}
function ago(t: number) {
  if (!t) return ''
  const s = now() - t
  if (s < 90) return Math.max(0, Math.round(s)) + 's'
  if (s < 5400) return Math.round(s / 60) + 'm'
  if (s < 172800) return (s / 3600).toFixed(s < 36000 ? 1 : 0) + 'h'
  return Math.round(s / 86400) + 'd'
}
const mmss = (left: number) => `${Math.floor(left / 60)}:${String(Math.floor(left % 60)).padStart(2, '0')}`
const lvl = (pct: number) => (pct >= 85 ? 'red' : pct >= 70 ? 'orange' : pct >= 50 ? 'yellow' : 'green')
const dur = (sec: number) => {
  sec = Math.max(0, Math.round(sec))
  const d = Math.floor(sec / 86400),
    h = Math.floor((sec % 86400) / 3600),
    m = Math.floor((sec % 3600) / 60)
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`
}
// Every time in the page is on the 24-hour clock, whatever the browser's language.
const clock = { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' } as const
/** Date and time in full, for hover texts. ts in milliseconds or ISO. */
const fullTime = (ts: string | number) => new Date(ts).toLocaleString([], { year: 'numeric', month: 'short', day: 'numeric', ...clock, second: '2-digit' })
const fmtTime = (ts: string | number) => {
  if (!ts) return ''
  const d = new Date(ts)
  return d.toLocaleString([], { month: 'short', day: 'numeric', ...clock })
}
/** The time alone today, with the date before that and the year when it isn't this one. */
const shortTime = (ts: string | number, today = new Date()) => {
  if (!ts) return ''
  const d = new Date(ts), sameYear = d.getFullYear() === today.getFullYear()
  return d.toLocaleString([], { ...clock,
    ...(d.toDateString() === today.toDateString() ? {} : { month: 'short', day: 'numeric', ...(sameYear ? {} : { year: 'numeric' }) }) })
}
export { fullTime, shortTime, k, usd, apiNote, subPrices, mmss, lvl, dur, ago, apiCostLabel, apiCostLine, apiCostTip, branchCostTip, fmtTime }

// Match server.py _pace before assigning a threshold color.
export function weeklyPace(used: number, resets: number, time: number) {
  if (!resets) return null
  const remainingTime = Math.max(0, Math.min(1, (resets - time) / 604800))
  const remainingLimit = Math.max(0.001, (100 - used) / 100)
  const pace = Math.min(9.99, remainingTime / remainingLimit)
  // Python rounds exact ties to even. Only odd eighths are exactly
  // representable in binary at the decimal midpoints for two places.
  return (pace * 8) % 4 === 1 ? Math.floor(pace * 100) / 100 : Number(pace.toFixed(2))
}

/** Simmer can name vague sessions with Haiku. Every other name is the user's. */
export const namedBy = (s: Pick<Session, 'named_by'>) => (s.named_by === 'haiku' ? 'named by Haiku' : 'named by you')

/** A path as one shell word, for a command the user pastes into Terminal. ~/ stays unquoted so the shell expands it. */
export function shellPath(path: string) {
  const home = path.startsWith('~/') ? '~/' : ''
  const rest = home ? path.slice(2) : path
  return home + (/^[\w@%+=:,./-]+$/.test(rest) ? rest : "'" + rest.replace(/'/g, "'\\''") + "'")
}
