import { useState } from 'react'
import type { Mode } from './recommend'
import { k } from './format'

/** What Strip can also remove, in the order of the mode's name. All on, unless the user takes one off. */
const EXTRAS = [
  ['mail', 'Agent chat', 'one table of the agents it wrote with stays'],
  ['calls', 'Empty tool calls', 'their output goes in any case'],
  ['hooks', 'Hook output and repeated reminders', ''],
  ['notices', 'Flags, model changes, commands, Simmer notes', ''],
] as const
export type Groups = Record<string, { count: number; tokens: number }>
type Est = { modes?: Record<string, Mode>; groups?: Groups }

/** The name of the Strip that goes with these ticks; plain Strip when the server can't do more. */
export function stripMode(off: string[], groups?: Groups) {
  if (!groups) return 'strip'
  return ['strip', ...EXTRAS.map(([id]) => id).filter((id) => !off.includes(id)), ...(off.includes('files') ? [] : ['files'])].join('+')
}

/** The estimates with that Strip among them: each group frees its own tokens on top of a plain Strip. */
export function withStrip<M extends Mode>(modes: Record<string, M> | undefined, groups: Groups | undefined, name: string) {
  const strip = modes?.strip
  if (!modes || !groups || !strip || strip.error || !strip.ctx || name === 'strip') return modes
  const freed = name.split('+').reduce((sum, id) => sum + (groups[id]?.tokens || 0), 0)
  const ctx = Math.max(strip.ctx - freed, 0)
  return { ...modes, [name]: { ...strip, ctx, cost: ((strip.cost || 0) * ctx) / strip.ctx } } as Record<string, M>
}

/** agent: this session gets its tasks by agent chat, so that stays unless the user ticks it. */
export function useStripOptions<M extends Mode>(sid: string, est: (Est & { modes?: Record<string, M> }) | undefined, agent = false) {
  const [picked, set] = useState<{ sid: string; off: string[] }>()
  const off = picked?.sid === sid ? picked.off : agent ? ['mail'] : []
  const name = stripMode(off, est?.groups)
  return {
    name,
    off,
    groups: est?.groups,
    modes: withStrip(est?.modes, est?.groups, name),
    mode: (mode: string) => (mode === 'strip' ? name : mode),
    toggle: (id: string) => set({ sid, off: off.includes(id) ? off.filter((x) => x !== id) : [...off, id] }),
  }
}

export function StripOptions({ off, groups, toggle, disabled, onPick }: {
  off: string[]; groups?: Groups; toggle: (id: string) => void; disabled?: boolean; onPick?: () => void
}) {
  if (!groups) return null
  const box = (id: string, label: string, hint: string) => (
    <label className="strip-option" key={id}>
      <input type="checkbox" checked={!off.includes(id)} disabled={disabled} onChange={() => { toggle(id); onPick?.() }} />
      <span>{label}{hint && <span className="hint"> · {hint}</span>}</span>
    </label>
  )
  return (
    <fieldset className="strip-options">
      <legend className="hint">Also remove</legend>
      {EXTRAS.filter(([id]) => groups[id]?.count).map(([id, label, what]) =>
        box(id, label, [groups[id].tokens >= 500 ? k(groups[id].tokens) : '', what].filter(Boolean).join(' · ')))}
      {box('files', 'Leave a list of the files it read and changed', '')}
    </fieldset>
  )
}
