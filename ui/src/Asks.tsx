import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent, type PointerEvent } from 'react'
import { useStore, load, resolve, save } from './store'
import { answerOf, current, given, prepare, questions, sendAnswers, setStatus, useAsks } from './questions'
import type { Answer, Ask, AskText } from './questions'
import { searchHref } from './search'
import { Chev } from './common'
import { md } from './text'
import type { Row, Session } from './types'

function useQuestions(s: Pick<Session, 'key' | 'asks'> | undefined) {
  const marks = useAsks((st) => st.marks)
  const local = useStore((st) => st.local)
  return useMemo(() => questions(s, marks, local), [s?.key, s?.asks, marks, local])
}
const outcome = (ask: Ask) =>
  ask.status === 'answered'
    ? 'Answered: ' + ([ask.answer?.pick, ask.answer?.text].filter(Boolean).join('. ') || 'on its way')
    : { open: '', done: 'Done', notneeded: 'Not needed', hidden: 'Hidden' }[ask.status]

function Text({ ask }: { ask: AskText }) {
  return <div className="ask-q md" dangerouslySetInnerHTML={{ __html: md(ask.question) }} />
}

/** Options and the user's own words for an open question. What they pick and type is a draft until they send it. */
function Reply({ s, ask }: { s: Session; ask: Ask }) {
  const answer = useAsks((st) => st.drafts[s.key]?.[ask.id]) ?? answerOf(ask)
  const { pick, text = '' } = answerOf(ask, { [ask.id]: answer })
  const box = useRef<HTMLTextAreaElement>(null)
  const set = (part: Answer) => prepare(s.key, ask.id, { pick, text, ...part })
  useLayoutEffect(() => {
    const t = box.current!
    t.style.height = 'auto'
    t.style.height = t.scrollHeight + t.offsetHeight - t.clientHeight + 'px'
  }, [text])
  return (
    <>
      {ask.options.length > 0 && (
        <div className="ask-options">
          {ask.options.map((o, i) => (
            <button key={i} aria-pressed={pick === o.label} onClick={() => set({ pick: pick === o.label ? undefined : o.label })}>
              <b>{o.label}</b>
              {o.note && <span>{o.note}</span>}
            </button>
          ))}
        </div>
      )}
      <textarea
        ref={box}
        rows={1}
        aria-label="Your own answer"
        placeholder={ask.options.length ? 'Or in your own words' : 'Your answer'}
        value={text}
        onChange={(e) => set({ text: e.target.value })}
        onKeyDown={(e) => {
          if (e.key !== 'Enter' || !(e.metaKey || e.ctrlKey) || e.nativeEvent.isComposing) return
          e.preventDefault()
          void sendAnswers(s)
        }}
      />
    </>
  )
}
function Send({ s }: { s: Session }) {
  useAsks()
  useStore((st) => st.local)
  const busy = useStore((st) => st.busy['asks:' + s.key])
  const { ready, notneeded } = current(s)
  const terminal = s.running && s.kind !== 'bg'
  return (
    <button
      className="primary ask-send"
      disabled={busy || terminal || !(ready.length + notneeded.length)}
      data-tip={
        terminal
          ? 'This session runs in a terminal window. Move it to the background to answer here'
          : 'Send all prepared answers in one message (⌘Enter)' +
            (notneeded.length ? '. It also tells the agent what is not needed' : '')
      }
      onClick={() => sendAnswers(s)}
    >
      {ready.length > 1 ? `Send ${ready.length} answers` : ready.length || !notneeded.length ? 'Send answer' : 'Tell the agent'}
    </button>
  )
}

/** A question where the agent asked it. Older wordings and other sessions' questions are only shown. */
function ChatCard({ part, pos }: { part: AskText; pos: number }) {
  const s = useStore((st) => resolve(st.data, st.selected))
  const ask = useQuestions(s).find((a) => a.id === part.id)
  const draft = useAsks((st) => !!s && !!ask && given(answerOf(ask, st.drafts[s.key])))
  const same = ask && ask.question === part.question && JSON.stringify(ask.options) === JSON.stringify(part.options)
  const live = s && ask && same && ask.status === 'open'
  return (
    <div className={'ask' + (live ? '' : ' settled')} data-ask={part.id} data-ask-pos={pos}>
      <Text ask={part} />
      {live ? (
        <>
          <Reply s={s} ask={ask} />
          {draft && (
            <div className="ask-actions">
              <Send s={s} />
            </div>
          )}
        </>
      ) : (
        <>
          {part.options.length > 0 && (
            <ul className="ask-was">
              {part.options.map((o, i) => (
                <li key={i}>
                  <b>{o.label}</b>
                  {o.note && ': ' + o.note}
                </li>
              ))}
            </ul>
          )}
          {ask && <div className="ask-outcome">{same ? outcome(ask) : 'Asked again later'}</div>}
        </>
      )}
    </div>
  )
}
/** An answer with question blocks: its text as usual, the blocks as cards. */
export function AskParts({ parts, pos }: { parts: NonNullable<Row['parts']>; pos: number }) {
  return parts.map((part, i) =>
    typeof part === 'string' ? (
      <div key={i} dangerouslySetInnerHTML={{ __html: md(part) }} />
    ) : 'question' in part ? (
      <ChatCard key={i} part={part} pos={pos} />
    ) : (
      <div key={i} className="small">✓ question settled</div>
    ),
  )
}

/** Over the message box: the prepared answers that go out with the next message. */
export function AnswersAlong({ s }: { s: Session }) {
  useAsks()
  useStore((st) => st.local)
  const { ready, notneeded } = current(s)
  if (!ready.length && !notneeded.length) return null
  return (
    <div className="answers-along" role="status">
      <span>Goes along with your message:</span>
      {ready.map(({ ask, answer }) => (
        <span className="answer-chip" key={ask.id} data-tip={ask.question}>
          <b>{[answer.pick, answer.text?.trim()].filter(Boolean).join(' · ')}</b>
          <button aria-label="Remove this answer" data-tip="Don't send this answer. The question stays open" onClick={() => prepare(s.key, ask.id, {})}>
            ×
          </button>
        </span>
      ))}
      {notneeded.length > 0 && (
        <span className="answer-chip" data-tip={notneeded.map((a) => a.question).join('\n')}>
          <b>{notneeded.length} not needed</b>
        </span>
      )}
    </div>
  )
}

function goTo(s: Session, ask: Ask) {
  const pane = document.querySelector<HTMLElement>('.conv')
  const card = pane?.querySelector<HTMLElement>(`[data-ask="${CSS.escape(ask.id)}"][data-ask-pos="${ask.pos}"]`)
  if (!pane || !card) {
    location.hash = searchHref({ key: s.key, sid: ask.sid, pos: ask.pos, who: 'assistant' })
    return
  }
  const { top, height } = card.getBoundingClientRect()
  pane.scrollTop += top - pane.getBoundingClientRect().top - Math.max(0, pane.clientHeight - height) / 2
  card.animate([{ outline: '3px solid var(--ask)' }, { outline: '3px solid transparent' }], 1800)
}

const WIDTH = 'sess.questions-width'
/** The left edge of the list: drag to resize, double-click for the usual width. */
const edge = {
  onPointerDown(e: PointerEvent<HTMLElement>) {
    if (e.button !== 0) return
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    e.currentTarget.classList.add('on')
  },
  onPointerMove(e: PointerEvent<HTMLElement>) {
    if (!e.currentTarget.hasPointerCapture(e.pointerId)) return
    const list = e.currentTarget.parentElement!
    const room = document.getElementById('main')!.clientWidth - (list.classList.contains('over') ? 0 : 420)
    const width = Math.round(Math.max(280, Math.min(room, list.getBoundingClientRect().right - e.clientX)))
    list.style.setProperty('--questions-width', width + 'px')
    save(WIDTH, width)
  },
  onLostPointerCapture(e: PointerEvent<HTMLElement>) {
    e.currentTarget.classList.remove('on')
  },
  onDoubleClick(e: MouseEvent<HTMLElement>) {
    e.currentTarget.parentElement!.style.removeProperty('--questions-width')
    save(WIDTH, null)
  },
}

const NARROW = 900 // beside a narrower chat the list lies over it, and starts folded
export function Questions({ s }: { s: Session }) {
  const list = useQuestions(s)
  const open = list.filter((a) => a.status === 'open')
  const untold = list.filter((a) => a.tell) // not needed, but the agent may still be waiting
  const settled = list.filter((a) => a.status !== 'open' && !a.tell).sort((a, b) => a.at - b.at)
  const drafts = useAsks((st) => st.drafts[s.key])
  const [narrow, setNarrow] = useState(() => (document.getElementById('main')?.clientWidth || 0) < NARROW)
  const [shown, setShown] = useState(() => ({ wide: true, narrow: false, ...load('sess.questions', {}) }))
  const [past, setPast] = useState(false)
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setNarrow(entry.contentRect.width < NARROW))
    observer.observe(document.getElementById('main')!)
    return () => observer.disconnect()
  }, [])
  // An answer that arrived is in the server's record: its draft is finished.
  useEffect(() => {
    for (const ask of s.asks || []) if (ask.status === 'answered' && drafts?.[ask.id]) prepare(s.key, ask.id)
  }, [s.asks, s.key, drafts])
  if (!open.length && !untold.length) return null
  const show = (value: boolean) => {
    const next = { ...shown, [narrow ? 'narrow' : 'wide']: value }
    setShown(next)
    save('sess.questions', next)
  }
  const width = load(WIDTH, 0)
  const count = open.length ? open.length + (open.length === 1 ? ' question' : ' questions') : 'Not told yet'
  if (!shown[narrow ? 'narrow' : 'wide'])
    return (
      <button className={'questions-strip' + (narrow ? ' over' : '')} data-tip="Show what the agent wants to know from you" onClick={() => show(true)}>
        {count}
      </button>
    )
  return (
    <section className={'questions' + (narrow ? ' over' : '')} aria-label="Questions" style={width ? ({ '--questions-width': width + 'px' } as CSSProperties) : undefined}>
      <div className="questions-edge" data-tip="Drag to resize the questions. Double-click to reset." {...edge} />
      <header>
        <strong>{count}</strong>
        <button data-tip="Fold the questions to a thin strip" onClick={() => show(false)}>
          Fold
        </button>
      </header>
      <div className="questions-list">
        {open.map((ask) => (
          <div className="ask" key={ask.id}>
            <Text ask={ask} />
            <Reply s={s} ask={ask} />
            <div className="ask-actions">
              <button
                data-tip="Show the message where this was asked"
                onClick={() => {
                  goTo(s, ask)
                  if (narrow) show(false)
                }}
              >
                Go to
              </button>
              <button data-tip="Settled already. Nothing is sent" onClick={() => setStatus(s, ask.id, 'done')}>
                Done
              </button>
              <button data-tip="No answer needed. The agent hears it when you send" onClick={() => setStatus(s, ask.id, 'notneeded')}>
                Not needed
              </button>
              <button data-tip="Take it off this list. Nothing is sent" onClick={() => setStatus(s, ask.id, 'hidden')}>
                Hide
              </button>
            </div>
          </div>
        ))}
        {untold.map((ask) => (
          <div className="ask settled" key={ask.id}>
            <Text ask={ask} />
            <div className="ask-outcome">Not needed. The agent doesn't know yet</div>
            <div className="ask-actions">
              <button data-tip="Put it back on the list" onClick={() => setStatus(s, ask.id, 'open')}>
                Undo
              </button>
              <button data-tip="Take it off this list without telling the agent" onClick={() => setStatus(s, ask.id, 'hidden')}>
                Hide
              </button>
            </div>
          </div>
        ))}
        {settled.length > 0 && (
          <button className="questions-past" aria-expanded={past} data-tip="Questions you answered, closed or hid" onClick={() => setPast(!past)}>
            <Chev open={past} /> {settled.length} answered or hidden
          </button>
        )}
        {past &&
          settled.map((ask) => (
            <div className="ask settled" key={ask.id}>
              <Text ask={ask} />
              <div className="ask-outcome">{outcome(ask)}</div>
              <div className="ask-actions">
                <button data-tip="Show the message where this was asked" onClick={() => goTo(s, ask)}>
                  Go to
                </button>
                <button data-tip="Put it back on the list" onClick={() => setStatus(s, ask.id, 'open')}>
                  Reopen
                </button>
              </div>
            </div>
          ))}
      </div>
      <footer>
        <Send s={s} />
      </footer>
    </section>
  )
}
