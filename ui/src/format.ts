import type { Cost, BranchCost, SummaryCost, Session } from './types'
let skew = 0
export function syncTime(server: number) {
  skew = server - Date.now() / 1000
}
export const now = () => Date.now() / 1000 + skew
const k = (n: number) => (n >= 1e6 ? (n / 1e6).toFixed(2) + 'M' : Math.round((n || 0) / 1000) + 'k')
// What usage really costs the user: the price of their plan against the API price of one full week, measured by the server
// (plan_value.py). Until a full week has been measured the ratio is 1 and every price is an API price.
// Prices sent back to the server (cold and slim quotes) stay in API dollars: convert only for display.
let SUB_WEEK: number | null = null
let SUBSIDY = 1
export function setPlanValue(value?: { ratio: number; week: number } | null) {
  SUB_WEEK = value?.week ?? null
  SUBSIDY = value?.ratio ?? 1
}
function usd(api: number) {
  const x = api / SUBSIDY
  if (x >= 0.0995) return apiDollars.format(x)
  if (x > 0 && x < 0.0005) return '<0.1¢'
  return (x * 100).toFixed(1) + '¢'
}
export function warmPerDay(s: Pick<Session, 'ctx' | 'cost'>) {
  return ((s.ctx || 0) * (s.cost?.cache_read_per_million || 0) * 32) / 1e6
}
const apiNote = (api: number) =>
  SUB_WEEK == null
    ? 'At API prices'
    : `At API prices: ${apiDollars.format(api)} (${Math.round(SUBSIDY)}× the subscription value)`
// The server words some cold-start questions itself, with an API price in them.
const subPrices = (text: string) => text.replace(/≈\$([\d.]+)/g, (_, n) => '≈' + usd(Number(n)))
const apiDollars = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

const compactTokens = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 0 })
const apiCostDate = new Intl.DateTimeFormat(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
function apiCostLabel(cost: SummaryCost | Cost | null, compact = false) {
  if (!cost) return 'No recorded usage'
  if (cost.usd == null) return compact ? `${compactTokens.format(cost.tokens.total)} tok` : 'no price'
  const value = cost.usd / SUBSIDY
  return compact && value >= 100 ? `$${Math.round(value).toLocaleString('en-US')}` : usd(cost.usd)
}
function apiCostLine(label: string, cost: SummaryCost | Cost | null) {
  let text = `${label} · ${apiCostLabel(cost)}`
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
    ...(cost.usd == null ? [] : [apiNote(cost.usd)]),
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
const fmtTime = (ts: string | number) => {
  if (!ts) return ''
  const d = new Date(ts)
  return d.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}
export { k, usd, apiNote, subPrices, SUB_WEEK, SUBSIDY, mmss, lvl, dur, ago, apiCostLabel, apiCostLine, apiCostTip, branchCostTip, fmtTime }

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
