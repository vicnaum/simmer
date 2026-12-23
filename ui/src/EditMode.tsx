import { useEffect, useState, type ReactNode } from 'react'
import { create } from 'zustand'
import { get } from './stream'
import { post, perform, notice, undoNotice } from './actions'
import { usd, k } from './format'

const tokens = (n: number) => (n < 1000 ? String(n) : k(n))
import type { Session } from './types'

// Edit mode: correct earlier messages (yours and Claude's answers) and keep everything after them. Changes are
// collected here and applied together; Claude then reloads the conversation and reads it from its cache up to the
// first change.
type Change = { kind: 'prompt' | 'text'; old: string; text: string }
type EditState = { on: Record<string, boolean>; changes: Record<string, Record<number, Change>> }
const useEdits = create<EditState>(() => ({ on: {}, changes: {} }))

export function startEditing(sid: string) {
  useEdits.setState((s) => ({ on: { ...s.on, [sid]: true } }))
}
function finish(sid: string) {
  useEdits.setState((s) => ({ on: { ...s.on, [sid]: false }, changes: { ...s.changes, [sid]: {} } }))
}
function setChange(sid: string, pos: number, change?: Change) {
  useEdits.setState((s) => {
    const mine = { ...(s.changes[sid] || {}) }
    if (change) mine[pos] = change
    else delete mine[pos]
    return { changes: { ...s.changes, [sid]: mine } }
  })
}
export const isEditing = (sid: string) => useEdits((s) => !!s.on[sid])

/** The message exactly as the conversation file holds it: rows on the page can be shortened. */
async function stored(text: string, pos: number, query: string) {
  const { texts } = await get<{ texts: string[] }>('/api/text?' + query + '&pos=' + pos)
  const head = text.replace(/\n… \[[\d,]+ more characters\]$/, '')
  const whole = texts.find((t) => t === text) ?? texts.find((t) => head && t.startsWith(head)) ?? (texts.length === 1 ? texts[0] : undefined)
  if (whole === undefined) throw new Error('This message is no longer in the conversation file. Refresh and try again.')
  return whole
}

/** A message in edit mode: shown as changed when it is, with Change and Revert under it. */
export function Editable({ sid, pos, kind, text, query, show }: {
  sid: string
  pos: number
  kind: 'prompt' | 'text'
  text: string
  query: string
  show: (text: string, changed: boolean) => ReactNode
}) {
  const on = useEdits((s) => !!s.on[sid])
  const change = useEdits((s) => s.changes[sid]?.[pos])
  const [draft, setDraft] = useState<{ old: string; text: string }>()
  const [state, setState] = useState('')
  if (!on) return show(text, false)
  async function open() {
    setState('Loading…')
    try {
      const old = change?.old ?? (await stored(text, pos, query))
      setDraft({ old, text: change?.text ?? old })
      setState('')
    } catch (e) {
      setState(e instanceof Error ? e.message : String(e))
    }
  }
  return (
    <div className={'editable' + (change ? ' changed' : '')}>
      {draft ? (
        <div className="edit-box">
          <textarea
            aria-label={kind === 'prompt' ? 'Your message' : "Claude's answer"}
            autoFocus
            value={draft.text}
            rows={Math.min(24, Math.max(3, draft.text.split('\n').length + 1))}
            onChange={(e) => setDraft({ ...draft, text: e.target.value })}
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                e.stopPropagation()
                setDraft(undefined)
              }
            }}
          />
          <div className="edit-actions">
            <button
              disabled={!draft.text.trim()}
              data-tip="Keep this change. Nothing is sent until you choose Apply below"
              onClick={() => {
                setChange(sid, pos, draft.text === draft.old ? undefined : { kind, old: draft.old, text: draft.text })
                setDraft(undefined)
              }}
            >
              Keep change
            </button>
            <button onClick={() => setDraft(undefined)}>Cancel</button>
          </div>
        </div>
      ) : (
        show(change ? change.text : text, !!change)
      )}
      {!draft && (
        <div className="edit-row-actions">
          {change && <span className="edit-tag">changed</span>}
          <button disabled={state === 'Loading…'} data-tip="Correct this message. Everything after it stays" onClick={open}>
            {change ? 'Change again' : 'Change'}
          </button>
          {change && (
            <button data-tip="Put the original text back" onClick={() => setChange(sid, pos)}>
              Revert
            </button>
          )}
          {state && state !== 'Loading…' && <span className="edit-error">{state}</span>}
        </div>
      )}
    </div>
  )
}

type Price = { tokens: number; before: number; after: number; steps: number; reach: boolean; warm: number; cold: number }

/** Above the message box in edit mode: what is changed, what applying it costs, Apply and Discard. */
export function EditBar({ s }: { s: Session }) {
  const on = useEdits((st) => !!st.on[s.sid])
  const changes = useEdits((st) => st.changes[s.sid])
  const list = Object.entries(changes || {}).map(([pos, c]) => ({ pos: Number(pos), ...c }))
  const first = list.length ? Math.min(...list.map((c) => c.pos)) : undefined
  const [price, setPrice] = useState<Price>()
  useEffect(() => {
    setPrice(undefined)
    if (!on || first === undefined) return
    const controller = new AbortController()
    get<Price>('/api/edit-price?' + new URLSearchParams({ sid: s.sid, pos: String(first) }), controller.signal)
      .then((p) => !controller.signal.aborted && setPrice(p))
      .catch(() => undefined)
    return () => controller.abort()
  }, [on, first, s.sid])
  if (!on) return null
  const busy = s.running && (s.status !== 'idle' || !!s.pending?.length)
  function apply() {
    return perform(s.sid, 'edit-messages', async () => {
      const r = await post<{ edited: number; undo: string; how: string }>('edit-messages', {
        sid: s.sid,
        edits: list.map((c) => ({ pos: c.pos, old: c.old, new: c.text })),
      })
      finish(s.sid)
      const what = r.edited === 1 ? '1 message' : r.edited + ' messages'
      undoNotice(s.title, what.charAt(0).toUpperCase() + what.slice(1) + ' edited', async () => {
        await post('edit-undo', { sid: s.sid, undo: r.undo })
        notice(s.sid, 'Edit undone.')
      })
      notice(s.sid, r.how === 'closed' ? 'Edited. Claude reads it when the session wakes.' : 'Edited. Claude reloaded the conversation.')
    })
  }
  return (
    <div className="edit-bar" role="region" aria-label="Edit mode">
      <div>
        <b>Edit mode</b>
        {' · '}
        {list.length === 0
          ? 'Choose Change on any of your messages or Claude’s answers. Everything after them stays.'
          : (list.length === 1 ? '1 message changed' : list.length + ' messages changed') +
            (busy ? ' · apply once Claude is idle and nothing runs in the background' : '')}
      </div>
      {price && list.length > 0 && (
        <div className="edit-price">
          {price.reach
            ? `Claude reads the ${tokens(price.before)} tokens before your first change from its cache and processes the ${tokens(price.after)} after it again: ≈${usd(price.warm, s.account)}`
            : `${price.steps ? `Your first change is ${price.steps} steps back, further than Claude’s cache looks back (about 20)` : 'Your first change is at the start, before Claude’s first saved cache point'}, so the whole conversation (${tokens(price.tokens)} tokens) is processed again, once: ≈${usd(price.cold, s.account)}`}
        </div>
      )}
      <div className="edit-actions">
        <button disabled={!list.length || busy} data-tip="Write the changes into the conversation and reload it" onClick={apply}>
          Apply
        </button>
        <button onClick={() => finish(s.sid)} data-tip={list.length ? 'Drop these changes and leave edit mode' : 'Leave edit mode'}>
          {list.length ? 'Discard' : 'Done'}
        </button>
      </div>
    </div>
  )
}
