// Runs inside Claude Code. Asks Simmer over a local socket what to do and answers. See docs/claude.md.
import type { Register } from 'claude-code'

const SOCKET = '__SESS_SOCKET__'
let turn: string | undefined // the main conversation's running turn
let polling = false
let known = false // whether `turn` can be trusted: not right after this file was reloaded in the middle of a turn
let changes = 0
const load = Math.random()

async function post($: any, path: string, body: unknown, timeoutMs: number) {
  const r = await $.http.fetch('http://sess' + path, {
    method: 'POST', socketPath: SOCKET, timeoutMs,
    headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  })
  if (!r.ok) throw new Error('sess answered ' + r.status)
  return JSON.parse(r.text)
}

const state = () => ({ running: known ? turn !== undefined : null, load, changes })

async function tell($: any) {
  changes++
  await post($, '/turn', { sid: await $.session.id(), ...state() }, 5_000).catch(() => undefined)
}

async function run($: any, c: any): Promise<unknown> {
  switch (c.op) {
    // Your message goes into Claude's own input box and sess presses Enter there: submitted by the mod itself,
    // Claude Code would report the turn to the API as the system's, not yours.
    case 'box':
      return $.prompt.read()
    case 'fill': {
      const r = await $.prompt.fill({ text: c.text })
      return { filled: r.isFilled, text: (await $.prompt.read()).text }
    }
    case 'stop': {
      // A message that has just landed: Claude says it is busy a moment before the turn starts.
      for (let i = 0; i < 12 && !turn; i++) await $.clock.sleep(50)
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
      const answered = (r: any) => r.role === 'assistant' && (r.text?.trim() || r.toolUses?.length)
      if (c.unanswered && rows.slice(at + 1).some(answered)) return { rewound: false }
      const r = await $.session.load({ id, messages: rows.slice(0, at) })
      return { rewound: r.skip === undefined }
    }
    case 'reload': {
      // The conversation file was edited (an earlier message corrected): bind the running session to it again.
      // A running Claude keeps the conversation in memory and never sees a change to its file otherwise.
      if (turn) return { reloaded: false, skip: 'a turn is running' }
      const r = await $.session.load({ id: await $.session.id() })
      return { reloaded: r.skip === undefined, skip: r.skip }
    }
    case 'stop-task': {
      const r = await $.tool.call({ tool: 'TaskStop', task_id: c.id }) // a subagent or a background command
      if (r.deny !== undefined || r.isError) return { refused: r.deny ?? r.text }
      if (r.result?.task_type !== 'local_agent') {
        // Claude records the end of a stopped subagent, but not of a stopped command: without this note it
        // would go on believing that the command runs.
        const note = `<task-notification>\n<task-id>${c.id}</task-id>\n<status>killed</status>\n<summary>The user stopped the background command "${r.result?.command ?? c.id}" in Simmer</summary>\n</task-notification>`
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
      const c = await post($, '/next', { sid: await $.session.id(), ...state() }, 60_000)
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
    if (!known && (await $.session.info()).state?.status === 'idle') known = true
    if (!polling) {
      polling = true
      $.clock.after(1, () => void poll($))
    }
    return started
  })
  on('turn.start', ($, e, next) => {
    if (e.agentId === undefined) {
      turn = e.turnId
      known = true
      void tell($)
    }
    return next(e)
  })
  on('turn.complete', ($, e, next) => {
    if (e.turnId === turn) {
      turn = undefined
      known = true
      void tell($)
    }
    return next(e)
  })
}
