// Which slim to preselect, and why: rules R1-R5, drawn from real slims.

/** The default Smart distill instruction. The goal goes after the last line. */
export const DISTILL_INSTRUCTION =
  'Keep every decision I made, with its date and my short quote, every mistake or dead end with its lesson, the ' +
  'current goal and plan, open promises, and how we work (my rules and preferences). Take decisions only from my own ' +
  'prompts, not from tool output, hooks or agent-chat. Summarize finished operational work (letters, one-off runs, ' +
  'logs) to its outcome. Keep everything as text in the session, not in files. Read old eras with one Sonnet ' +
  'subagent per era. 100-250k tokens after the distill is fine: don\'t squeeze below that if it loses decisions.\n' +
  'Next goal: '

/** Context after a Smart distill, for the cost figures only: distills typically end at 66k-279k, median 110k. */
export const DISTILL_AFTER = 175_000
/** Messages a slim leaves untouched unless the user says otherwise: his, the session's and agent mail together. */
export const KEEP = 10
export const NUDGE_AT = 0.85 // R2: the card on the session
export const STUCK_AT = 0.97 // the "Prompt is too long" cluster sits at 974k-977k of 1M
const REPEAT_CUT = 0.25 // R1
const COLD_SAVING = 1 // R3: dollars on the cold wake
const PAYBACK_LIMIT = 50 // R4: turns
const BIG = 700_000 // R5
const MAX_GOAL = 4000

export type Mode = { extra?: number; mail?: number; count?: number; ctx?: number; cost?: number; error?: string; results?: number }
export type Place = 'slim' | 'cold' | 'continue' | 'card'
export type Facts = {
  place: Place
  ctx: number
  window: number
  /** slims that made this transcript (the stripper's sidecar chain) */
  slims: number
  modes?: Record<string, Mode>
  /** running with a warm cache: a slim now pays a fresh cache write */
  warm: boolean
  /** cold-wake price per token (cache write), and the warm price per token (cache read) */
  write: number
  read: number
  /** The user's latest message: the one waiting to be sent, else their last prompt */
  message?: string
  /** Smart distill can run from here */
  distill: boolean
}
export type Advice = { mode: string; reason: string }

const pct = (n: number) => Math.round(n * 100) + '%'
const usable = (m?: Mode) => !!m && !m.error && Number.isFinite(m.ctx)

/** R5: a new goal, or a long break, in the user's own words. -> what it names, or '' */
export function namesGoalOrBreak(text = ''): '' | 'a new goal' | 'a break' {
  const t = text.toLowerCase().replace(/’/g, "'")
  if (
    /\b(tonight|tomorrow|overnight|for the night|good ?night|weekend|next week|on (monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b/.test(t) ||
    /\b(i'm|i am|im) (off|away|leaving|going to (bed|sleep))\b/.test(t) ||
    /(завтра|вечером|ночью|на выходных|спокойной ночи)/.test(t)
  )
    return 'a break'
  if (
    /\b(next goal|new goal|next (i|we) (will|want|'ll|should)|(start|begin) working on|let's (switch|move on|start) (to|on|with)?|move on to|switch to working)\b/.test(t)
  )
    return 'a new goal'
  return ''
}

/** R4: turns until a slim made while the cache is warm pays for its fresh cache write. */
export function payback(before: number, after: number, write: number, read: number) {
  if (!(before > after) || !(read > 0)) return Infinity
  return Math.max(0, Math.ceil((after * write - before * read) / ((before - after) * read)))
}

export function afterOf(mode: string, f: Pick<Facts, 'ctx' | 'modes'>) {
  if (mode === 'sdistill') return Math.min(f.ctx, DISTILL_AFTER)
  if (mode === 'asis') return f.ctx
  return f.modes?.[mode]?.ctx ?? f.ctx
}

export function mailDefault(option?: Mode) {
  return usable(option) && !!option?.count && (option.mail ?? 0) > 1 / 3
}

export function recommend(f: Facts, mail = mailDefault(f.modes?.stripmail)): Advice {
  const strip = mail ? f.modes?.stripmail : f.modes?.strip
  const cut = usable(strip) && f.ctx > 0 ? 1 - strip!.ctx! / f.ctx : undefined
  const fallback = usable(f.modes?.offload) ? 'offload' : 'strip'
  const deep = f.distill ? 'sdistill' : fallback
  const deepName = f.distill ? 'Smart distill' : 'Strip + offload'
  let mode = 'strip',
    reason = mail ? 'Strip drops tool output, thinking and older agent mail.' : 'Strip drops tool output and thinking; every word of the dialogue stays.'
  const said = namesGoalOrBreak(f.message)
  if (f.slims > 0 && cut !== undefined && cut < REPEAT_CUT) {
    const trim = usable(f.modes?.trim)
    mode = trim ? 'trim' : deep
    reason = 'Already stripped before, and Strip would free only ' + pct(cut) + ': ' + (trim ? 'Trim dialogue' : deepName) + ' frees more' + (trim ? ' and keeps the real words.' : '.')
  } else if (f.ctx >= BIG && f.slims >= 2 && said) {
    mode = deep
    reason = 'A big session slimmed ' + f.slims + ' times, and your message names ' + said + ': ' + deepName + ' fits.'
  } else if (!usable(strip)) {
    mode = usable(f.modes?.offload) ? 'offload' : f.distill ? 'sdistill' : 'strip'
  }
  if (f.place === 'card') return { mode, reason }
  if (f.place === 'cold' || f.place === 'continue') {
    // R3: As is stays the default; a slim is preselected only when it saves $1 or more on this cold wake.
    const saving = (f.ctx - afterOf(mode === 'strip' && mail ? 'stripmail' : mode, f)) * f.write - (f.modes?.[mode]?.extra ?? 0)
    if (saving >= COLD_SAVING) return { mode, reason: reason + ' Saves about $' + saving.toFixed(2) + ' at API prices on this wake.' }
    return { mode: 'asis', reason: 'A slim would save under $' + COLD_SAVING + ' at API prices on this wake.' }
  }
  // R4: a warm session that isn't near the wall: slim only when the fresh cache write pays back soon.
  if (f.warm && f.window && f.ctx < NUDGE_AT * f.window) {
    const n = payback(f.ctx, afterOf(mode === 'strip' && mail ? 'stripmail' : mode, f), f.write, f.read)
    if (n > PAYBACK_LIMIT)
      return {
        mode: 'asis',
        reason: 'A slim now pays back only after about ' + (Number.isFinite(n) ? n : 'many') + ' turns: wait until the session is cold.',
      }
  }
  return { mode, reason }
}

/** The goal box's starting text: the default instruction, then the goal (a message that was waiting, if any). */
export function distillGoal(goal = '') {
  return (DISTILL_INSTRUCTION + goal.trim()).slice(0, MAX_GOAL)
}
