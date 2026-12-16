import type { Row } from './types'
const isKeepalivePing = (r: Row) => r.k === 'peer' && (r.text || '').includes('[agent-chat keepalive]')
// the replies a keepalive ping expects: "ok", "KEEPALIVE: stop" or "KEEPALIVE: <N>h"
const keepaliveReply = (r: Row) =>
  r.k === 'text' && /^(ok\.?|KEEPALIVE:\s*(stop|\d+(\.\d+)?\s*h))$/i.test((r.text || '').trim())
    ? (r.text || '').trim().toLowerCase().includes('stop')
      ? 'stop'
      : 'ok'
    : null
// The answer addressed to the user: the last text row of each turn the user started (their prompt, typed or absorbed
// mid-turn). Turns started by agent-chat mail or task notices are talk with other agents, not highlighted.
// The current turn's last text only counts once that turn has ended.
export function finalAnswers(rows: Row[], busy: boolean) {
  const out = new Set<number>()
  let byUser = false,
    last: number | null = null
  const close = () => {
    if (byUser && last != null) out.add(last)
  }
  for (const r of rows) {
    if (r.k === 'prompt' || r.k === 'peer' || (r.k === 'notify' && r.summary !== 'interrupted')) {
      if (r.k === 'peer' && /\[agent-chat keepalive\]/.test(r.text || '')) continue // pings don't start a turn
      close()
      // A finished background task or subagent continues the turn that started it: the answer after it
      // is still addressed to whoever asked. Only a prompt or a peer message changes who that is.
      if (r.k !== 'notify') byUser = r.k === 'prompt'
      last = null
    } else if (r.k === 'text' && !keepaliveReply(r)) last = r.pos
  }
  if (!busy) close()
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
