import { useState } from 'react'
import { useStore, load, save } from './store'
import { enqueue } from './delivery'
import { md } from './text'
import { now } from './format'
import type { Session } from './types'

// Claude Code's plan for review (/plan): it writes plan-for-review.md and shows it in a terminal sidebar with
// Start and comments. Start sends "Start the plan"; a comment sends "On the plan: …" (in the terminal the line is
// attached out of sight, so from here the line goes into the message itself).
export type ReviewPlan = { text: string; mtime: number; path: string; born?: number; started?: boolean }
type Line = { kind: 'title' | 'head' | 'item' | 'text'; text: string }
const HIDDEN = 'sess.plan-hidden'
const MAX_AGE = 3 * 86400

function lines(src: string): Line[] {
  const out: Line[] = []
  for (const raw of src.split('\n')) {
    if (!raw.trim()) continue
    const t = raw.trim()
    if (/^#\s/.test(t)) out.push({ kind: 'title', text: t.replace(/^#\s+/, '') })
    else if (/^#{2,}\s/.test(t)) out.push({ kind: 'head', text: t.replace(/^#+\s+/, '') })
    else if (/^([-*]|\d+[.)])\s/.test(t)) out.push({ kind: 'item', text: t })
    else if (/^\s/.test(raw) && out.at(-1)?.kind === 'item') out.at(-1)!.text += ' ' + t // wrapped item
    else out.push({ kind: 'text', text: t })
  }
  return out
}
const seconds = (ts: string | number) => (typeof ts === 'number' ? (ts > 1e12 ? ts / 1000 : ts) : Date.parse(ts) / 1000)
const plain = (line: string) => line.replace(/^([-*]|\d+[.)])\s+/, '').replace(/[*_`]/g, '')

export function PlanCard({ s }: { s: Session }) {
  const plan = useStore((st) => st.conversations[s.sid]?.activity?.plan)
  // Started: a "Start the plan" message newer than the plan's last edit.
  const started = useStore((st) =>
    !!plan && !!st.conversations[s.sid]?.rows.some((r) => r.k === 'prompt' && r.text.trim() === 'Start the plan' && seconds(r.ts) >= plan.mtime - 1),
  )
  const [hidden, setHidden] = useState(() => load<Record<string, number>>(HIDDEN, {})[s.sid])
  const shown = useStore((st) => !!plan && st.planShown[s.sid] === (plan.born ?? plan.mtime))
  const [active, setActive] = useState<number | null>(null)
  const [comment, setComment] = useState('')
  const [general, setGeneral] = useState('')
  // A plan counts by when it was written (born): Claude keeps editing the file after Start.
  const id = plan ? (plan.born ?? plan.mtime) : 0
  if (!plan || (!shown && (started || plan.started || hidden === id || hidden === plan.mtime || now() - plan.mtime > MAX_AGE)))
    return null
  const rows = lines(plan.text)
  const send = (text: string) => enqueue(s, text)
  const lineComment = (i: number) => {
    if (!comment.trim()) return
    send('On the plan, about the line "' + plain(rows[i].text) + '": ' + comment.trim())
    setComment('')
    setActive(null)
  }
  const hide = () => {
    save(HIDDEN, { ...load<Record<string, number>>(HIDDEN, {}), [s.sid]: id })
    setHidden(id)
    useStore.setState((st) => ({ planShown: { ...st.planShown, [s.sid]: 0 } }))
  }
  return (
    <div className="card plan-card">
      <div className="plan-card-head">
        <h3>Plan for review</h3>
        <span className="mute">Click a line to comment on it</span>
      </div>
      <div className="plan-body">
        {rows.map((r, i) => (
          <div key={i} className={'plan-line plan-' + r.kind + (active === i ? ' active' : '')}>
            <div
              className="plan-text"
              role="button"
              tabIndex={0}
              data-tip="Comment on this line"
              onClick={() => { setActive(active === i ? null : i); setComment('') }}
              onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); setActive(i) } }}
              dangerouslySetInnerHTML={{ __html: md(r.text) }}
            />
            {active === i && (
              <input
                className="plan-comment"
                autoFocus
                placeholder="Your comment on this line, Enter to send"
                value={comment}
                onChange={(e) => setComment(e.target.value)}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing) return
                  if (e.key === 'Enter') { e.preventDefault(); lineComment(i) }
                  if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); setActive(null) }
                }}
              />
            )}
          </div>
        ))}
      </div>
      <div className="row plan-actions">
        <button className="primary" data-tip='Sends "Start the plan", like Start in the terminal' onClick={() => send('Start the plan')}>
          Start
        </button>
        <input
          className="plan-comment grow"
          placeholder="Comment on the whole plan…"
          value={general}
          onChange={(e) => setGeneral(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.key !== 'Enter' || !general.trim()) return
            e.preventDefault()
            send('On the plan: ' + general.trim())
            setGeneral('')
          }}
        />
        <button data-tip="Hide this plan. Show it again from the … menu. The terminal keeps its own sidebar." onClick={hide}>
          Hide
        </button>
      </div>
    </div>
  )
}
