// Runs inside Claude Code. Asks sess over a local socket what to do and answers. See docs/mod-bridge.md.
import type { Register } from 'claude-code'

const SOCKET = '__SESS_SOCKET__'
let turn: string | undefined // the main conversation's running turn
let polling = false

async function post($: any, path: string, body: unknown, timeoutMs: number) {
  const r = await $.http.fetch('http://sess' + path, {
    method: 'POST', socketPath: SOCKET, timeoutMs,
    headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  })
  if (!r.ok) throw new Error('sess answered ' + r.status)
  return JSON.parse(r.text)
}

async function run($: any, c: any): Promise<unknown> {
  switch (c.op) {
    case 'send': {
      // Only what the user wrote in sess comes this way, so it is sent as their own words.
      if (turn && !c.now) return { busy: true }
      const sent = $.prompt.submit({ text: c.text, asUser: true, ...(c.now || c.ended ? { wait: false } : {}) })
      // Mid-turn it resolves only when Claude reads it: sess checks the transcript for that.
      if (c.now && turn) { void sent.catch(() => undefined); return { queued: true } }
      const r = await sent
      return r.drop === undefined ? { sent: true } : { drop: r.drop }
    }
    case 'stop': {
      const id = turn
      if (!id) return { stopped: false }
      await $.turn.abort({ turnId: id })
      return { stopped: true }
    }
    case 'rewind': {
      // Take this message and everything after it out of the conversation (a row's handle is its transcript uuid).
      const id = await $.session.id()
      const rows = await $.session.messages({ id })
      if (turn || 'deny' in rows) return { rewound: false }
      const at = rows.findIndex((r: any) => r.role === 'user' && r.handle === c.uuid)
      if (at < 1) return { rewound: false } // not there, or the first message: one row has to stay
      if (c.unanswered && rows.slice(at + 1).some((r: any) => r.role === 'assistant')) return { rewound: false }
      const r = await $.session.load({ id, messages: rows.slice(0, at) })
      return { rewound: r.skip === undefined }
    }
    case 'stop-task': {
      const r = await $.tool.call({ tool: 'TaskStop', task_id: c.id }) // a subagent or a background command
      if (r.deny !== undefined || r.isError) return { refused: r.deny ?? r.text }
      if (r.result?.task_type !== 'local_agent') {
        // Claude records the end of a stopped subagent, but not of a stopped command: without this note it
        // would go on believing that the command runs.
        const note = `<task-notification>\n<task-id>${c.id}</task-id>\n<status>killed</status>\n<summary>The user stopped the background command "${r.result?.command ?? c.id}" in the sess app</summary>\n</task-notification>`
        await $.session.append({ message: { type: 'user', content: [{ type: 'text', text: note }] } }).catch(() => undefined)
      }
      return { stopped: true }
    }
    case 'tell-agent': {
      const r = await $.session.send({ to: { agentId: c.id }, text: c.text })
      return r.isDelivered ? { sent: true } : { refused: r.reason ?? 'not delivered' }
    }
    default: return { error: 'unknown command' }
  }
}

async function poll($: any) {
  for (;;) {
    try {
      const c = await post($, '/next', { sid: await $.session.id() }, 60_000)
      if (c.replaced) break
      if (c.n === undefined) continue
      void run($, c)
        .catch(error => ({ error: String(error?.message ?? error) }))
        .then(value => post($, '/done', { n: c.n, value }, 10_000))
        .catch(() => undefined)
    } catch {
      await $.clock.sleep(1000) // sess is closed or restarting
    }
  }
  polling = false
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    if (!polling) {
      polling = true
      $.clock.after(1, () => void poll($))
    }
    return started
  })
  on('turn.start', ($, e, next) => {
    if (e.agentId === undefined) turn = e.turnId
    return next(e)
  })
  on('turn.complete', ($, e, next) => {
    if (e.turnId === turn) turn = undefined
    return next(e)
  })
}
