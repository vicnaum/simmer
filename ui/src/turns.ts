import type { Row } from './types'
const isKeepalivePing = (r: Row) => r.k === 'peer' && (r.text || '').includes('[agent-chat keepalive]')
// the replies a keepalive ping expects: "ok", "KEEPALIVE: stop" or "KEEPALIVE: <N>h"
const keepaliveReply = (r: Row) =>
  r.k === 'text' && /^(ok\.?|KEEPALIVE:\s*(stop|\d+(\.\d+)?\s*h))$/i.test((r.text || '').trim())
    ? (r.text || '').trim().toLowerCase().includes('stop')
      ? 'stop'
      : 'ok'
    : null
/** Longer than this without anything following a text means the session had gone idle after it. */
const IDLE_MS = 20_000
const ms = (ts: Row['ts']) => (typeof ts === 'number' ? ts * (ts < 1e12 ? 1000 : 1) : Date.parse(ts))
// The answers to look at, in green: the last text of each turn the user started, and the last text before the session
// went idle, whoever started that turn. In a run of agent mail only the latest of those counts, so it moves on as the
// work does and stays while the session is busy again. The current turn's last text only counts once it has ended.
export function finalAnswers(rows: Row[], busy: boolean) {
  const out = new Set<number>()
  let byUser = false,
    last: Row | undefined, // the current turn's last text
    ended = false, // nothing came after it in its turn
    idle: number | undefined // the latest text the session went idle after, since the user's last message
  for (const r of rows) {
    if (r.k === 'prompt' || r.k === 'peer' || (r.k === 'notify' && r.summary !== 'interrupted')) {
      if (last && ended && ms(r.ts) - ms(last.ts) > IDLE_MS) idle = last.pos
      if (isKeepalivePing(r)) continue // pings don't start a turn
      if (byUser && last) out.add(last.pos)
      // A finished background task or subagent continues the turn that started it: the answer after it
      // is still addressed to whoever asked. Only a prompt or a peer message changes who that is.
      if (r.k !== 'notify') byUser = r.k === 'prompt'
      if (r.k === 'prompt') {
        if (idle !== undefined) out.add(idle)
        idle = undefined
      }
      last = undefined
    } else if (r.k === 'text' && !keepaliveReply(r)) {
      last = r
      ended = true
    } else if (r.k === 'tool' || r.k === 'result') ended = false
  }
  if (!busy && last) idle = last.pos
  if (idle !== undefined) out.add(idle)
  return out
}
export function collapsePokes(rows: Row[]) {
  const out: Row[] = []
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i]
    if (isKeepalivePing(r)) {
      let j = i + 1
      while (j < rows.length && rows[j].k === 'thinking') j++
      const reply = j < rows.length ? keepaliveReply(rows[j]) : null
      if (reply) {
        const last = out.at(-1)
        if (last?.k === 'poke') {
          last.times!.push(r.ts)
          if (reply === 'stop') last.stops!++
        } else
          out.push({ k: 'poke', text: '', pos: r.pos, ts: r.ts, times: [r.ts], stops: reply === 'stop' ? 1 : 0 })
        i = j
        continue
      }
    }
    out.push(r)
  }
  return out
}
