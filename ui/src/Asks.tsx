import { useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent, type PointerEvent } from 'react'
import { useStore, load, resolve, save } from './store'
import { cardKey, answerOf, current, given, prepare, prepared, questions, sendAnswers, setStatus, useAsks } from './questions'
import type { Answer, Ask, AskText, Kind } from './questions'
import { searchHref } from './search'
import { Chev, When } from './common'
import { md } from './text'
import type { Row, Session } from './types'

function useQuestions(s: Pick<Session, 'key' | 'asks'> | undefined) {
  const marks = useAsks((st) => st.marks)
  const local = useStore((st) => st.local)
  return useMemo(() => questions(s, marks, local), [s?.key, s?.asks, marks, local])
}
const outcome = (ask: Ask) =>
  ask.status === 'answered'
    ? ([ask.kind === 'report' ? 'Replied' : ask.kind === 'decision' ? 'Challenged' : ask.kind === 'todo' ? '' : 'Answered',
        [ask.answer?.pick, ask.answer?.text].filter(Boolean).join('. ') || 'on its way'].filter(Boolean).join(': '))
    : { open: '', done: ask.kind === 'decision' || ask.kind === 'report' ? 'Seen' : 'Done', notneeded: 'Not needed', hidden: 'Hidden' }[ask.status]

function Text({ ask, ts }: { ask: AskText; ts?: string | number }) {
  return (
    <div className="ask-text">
      {!!ts && <When ts={ts} className="ask-when" />}
      {ask.kind === 'report' && <span className="report-state">{ask.state}</span>}
      <div className="ask-q md" dangerouslySetInnerHTML={{ __html: md(ask.question) }} />
    </div>
  )
}

/** Options and the user's own words for an open question. What they pick and type is a draft until they send it. */
function Reply({ s, ask, send }: { s: Session; ask: Ask; send?: () => void }) {
  const hint = ask.kind === 'report' ? 'Your reply' : ask.kind === 'todo' ? 'Comment' : ask.kind === 'decision' ? 'Your challenge' : 'Your own answer'
  const { pick, text = '' } = answerOf(ask, useAsks((st) => st.drafts[s.key]))
  const box = useRef<HTMLTextAreaElement>(null)
  const set = (part: Answer) => prepare(s.key, cardKey(ask), { pick, text, ...part, ...(ask.kind === 'report' ? { report_ts: ask.ts } : {}) })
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
        aria-label={hint}
        placeholder={ask.kind && ask.kind !== 'ask' ? hint : ask.options.length ? 'Or in your own words' : 'Your answer'}
        value={text}
        onChange={(e) => set({ text: e.target.value })}
        onKeyDown={(e) => {
          if (e.key !== 'Enter' || !(e.metaKey || e.ctrlKey) || e.nativeEvent.isComposing) return
          e.preventDefault()
          if (send) send()
          else if (!readOnlyTerminal(s)) void sendAnswers(s)
        }}
      />
    </>
  )
}
function readOnlyTerminal(s: Session) {
  return s.cli !== 'codex' && s.running && s.kind !== 'bg'
}

function Send({ s }: { s: Session }) {
  useAsks()
  useStore((st) => st.local)
  const busy = useStore((st) => st.busy['asks:' + s.key])
  const { ready, notneeded } = current(s)
  const terminal = readOnlyTerminal(s)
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

const Prepared = () => <div className="ask-prepared">✓ Answered, not sent yet</div>

function Actions({ s, ask, jump }: { s: Session; ask: Ask; jump?: () => void }) {
  const id = cardKey(ask)
  const drafts = useAsks((st) => st.drafts[s.key])
  const answer = answerOf(ask, drafts)
  const { text } = answer
  const [challenge, setChallenge] = useState(false)
  const busy = useStore((st) => st.busy['asks:' + s.key])
  const terminal = readOnlyTerminal(s)
  const go = jump && <button onClick={jump}>Go to</button>
  const comment = text?.trim() ? ', with comment' : ''
  const hide = <button data-tip="Take it off this list. Nothing is sent" onClick={() => setStatus(s, id, 'hidden')}>Hide</button>
  if (ask.kind === 'todo') {
    const send = (pick: string) => {
      if (!terminal && !busy) void sendAnswers(s, undefined, { ask, answer: { pick, text: text?.trim() } })
    }
    return <>
      <Reply s={s} ask={ask} send={() => send('Done')} />
      <div className="ask-actions" data-tip={terminal ? 'Move this session to the background to reply here' : undefined}>
        <button className="todo-done" disabled={terminal || busy} onClick={() => send('Done')}>{comment ? 'Done' + comment : 'Done!'}</button>
        <button disabled={terminal || busy} onClick={() => send('Not needed')} data-tip="Tell the agent, with your comment if you wrote one">Not needed{comment}</button>
        <button disabled={terminal || busy} onClick={() => send("Won't do")}>Don't want to{comment}</button>
        {hide}{go}
      </div>
    </>
  }
  if (ask.kind === 'decision' || ask.kind === 'report') return <>
    {(challenge || text) && <Reply s={s} ask={ask} />}
    <div className="ask-actions">
      {ask.status === 'open' ? (
        <button data-tip="Mark seen without sending" onClick={() => seen(s, ask)}>{ask.kind === 'report' ? 'Seen' : 'OK'}</button>
      ) : <span className="ask-outcome">Seen</span>}
      {challenge || text ? <Send s={s} /> : <button onClick={() => setChallenge(true)}>{ask.kind === 'report' ? 'Reply…' : 'Challenge…'}</button>}
      {go}
    </div>
  </>
  return <>
    <Reply s={s} ask={ask} />
    {jump ? <div className="ask-actions">
      {go}
      <button data-tip="Settled already. Nothing is sent" onClick={() => setStatus(s, id, 'done')}>Done</button>
      <button data-tip="No answer needed. The agent hears it when you send" onClick={() => setStatus(s, id, 'notneeded')}>Not needed{comment}</button>
      {hide}
    </div> : given(answer) &&
      <div className="ask-actions"><Send s={s} /></div>}
  </>
}

const seen = (s: Session, ask: Ask) => setStatus(s, cardKey(ask), 'done', ask.kind === 'report' ? ask.ts : undefined)

/** Only the actual conversation can acknowledge a report. A quick scroll, covered window,
 *  duplicate older wording or an explicit Reopen must not settle it. */
function useReportSeen(s: Session | undefined, ask: Ask | undefined) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const card = ref.current
    if (!card || !s || !ask || ask.kind !== 'report' || ask.status !== 'open' || ask.at !== ask.ts || ask.answer) return
    const body = card.querySelector('.ask-q')!
    let timer: number
    const check = () => {
      clearTimeout(timer)
      timer = window.setTimeout(() => {
        if (!document.hasFocus() || document.visibilityState !== 'visible') return
        const rect = body.getBoundingClientRect()
        if (body.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + Math.min(12, rect.height / 2)))) void seen(s, ask)
      }, 600)
    }
    const observer = new IntersectionObserver(check, { threshold: [0, 0.5, 1] })
    observer.observe(body)
    window.addEventListener('focus', check)
    document.addEventListener('visibilitychange', check)
    return () => {
      clearTimeout(timer)
      observer.disconnect()
      window.removeEventListener('focus', check)
      document.removeEventListener('visibilitychange', check)
    }
  }, [s?.key, s?.sid, ask?.ts, ask?.at, ask?.status, ask?.id, ask?.kind, ask?.pos, ask?.answer])
  return ref
}

/** A question where the agent asked it. Older wordings and other sessions' questions are only shown. */
function ChatCard({ part, pos, sid, ts }: { part: AskText; pos: number; sid?: string; ts?: string | number }) {
  const s = useStore((st) => resolve(st.data, st.selected))
  const ask = useQuestions(s).find((a) => cardKey(a) === cardKey(part))
  const [expanded, expand] = useState(false)
  const same = ask && (ask.kind !== 'report' || (ask.pos === pos && ask.sid === sid && ask.state === part.state)) && ask.question === part.question && JSON.stringify(ask.options) === JSON.stringify(part.options)
  const report = useReportSeen(s, same ? ask : undefined)
  const waits = useAsks((st) => !!s && !!ask && !!same && prepared(ask, st.drafts[s.key]))
  const live = s && ask && same && (ask.status === 'open' || (ask.kind === 'report' && ask.status === 'done'))
  return (
    <div ref={report} className={`ask ${part.kind || ''}${live ? '' : ' settled'}${waits ? ' prepared' : ''}`} data-ask={cardKey(part)} data-ask-pos={pos}>
      {part.kind === 'decision' && (
        <button className="decision-summary" aria-expanded={expanded} onClick={() => expand(!expanded)}>
          <Chev open={expanded} />{expanded ? 'Decision' : part.question.split(/(?<=[.!?])\s|\n/)[0].replace(/[*`]/g, '')}
        </button>
      )}
      {(part.kind !== 'decision' || expanded) && <>
        {waits && <Prepared />}
        <Text ask={part} ts={ts} />
        {live ? (
          <Actions s={s} ask={ask} />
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
            {ask && <div className="ask-outcome">{same ? outcome(ask) : ask.kind === 'report' ? 'Updated later' : 'Asked again later'}</div>}
          </>
        )}
      </>}
    </div>
  )
}
/** An answer with question blocks: its text as usual, the blocks as cards. */
export function AskParts({ parts, pos, sid, ts }: { parts: NonNullable<Row['parts']>; pos: number; sid?: string; ts?: string | number }) {
  return parts.map((part, i) =>
    typeof part === 'string' ? (
      <div key={i} dangerouslySetInnerHTML={{ __html: md(part) }} />
    ) : 'question' in part ? (
      <ChatCard key={i} part={part} pos={pos} sid={sid} ts={ts} />
    ) : (
      <div key={i} className="small">✓ {part.kind === 'todo' ? 'task' : part.kind === 'decision' ? 'decision' : 'question'} settled</div>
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
        <span className="answer-chip" key={cardKey(ask)} data-tip={ask.question}>
          <b>{[answer.pick, answer.text?.trim()].filter(Boolean).join(' · ')}</b>
          <button aria-label="Remove this answer" data-tip="Don't send this answer. The question stays open" onClick={() => prepare(s.key, cardKey(ask), {})}>
            ×
          </button>
        </span>
      ))}
      {notneeded.length > 0 && (
        <span className="answer-chip" data-tip={notneeded.map(({ ask, comment }) => ask.question + (comment ? '\n' + comment : '')).join('\n')}>
          <b>{notneeded.length} not needed</b>
        </span>
      )}
    </div>
  )
}

function goTo(s: Session, ask: Ask) {
  const pane = document.querySelector<HTMLElement>('.conv')
  const card = pane?.querySelector<HTMLElement>(`[data-ask="${CSS.escape(cardKey(ask))}"][data-ask-pos="${ask.pos}"]`)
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

const NARROW = 900 // beside a narrower chat the list lies over it
const PHONE = 540 // there it would hide the whole chat, so it opens only by hand
const FOLDS = 'sess.cards-folded'
/** The list is open unless the user folded it, and a card that came after that opens it again. */
export const isFolded = (folded: string[] | undefined, cards: string[], phone: boolean) =>
  phone || (!!folded && cards.every((card) => folded.includes(card)))
export function Questions({ s }: { s: Session }) {
  const list = useQuestions(s)
  const open = list.filter((a) => a.status === 'open')
  const untold = list.filter((a) => a.tell) // not needed, but the agent may still be waiting
  const settled = list.filter((a) => a.status !== 'open' && !a.tell).sort((a, b) => b.at - a.at)
  const drafts = useAsks((st) => st.drafts[s.key])
  const [narrow, setNarrow] = useState(() => (document.getElementById('main')?.clientWidth || 0) < NARROW)
  const [folds, setFolds] = useState(() => load<Record<string, string[]>>(FOLDS, {}))
  const [opened, setOpened] = useState(false) // by hand, on a phone
  const [past, setPast] = useState(false)
  const [review, setReview] = useState(false) // the past cards, opened by hand while nothing is open
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setNarrow(entry.contentRect.width < NARROW))
    observer.observe(document.getElementById('main')!)
    return () => observer.disconnect()
  }, [])
  // A delivered answer or an acknowledged decision has no pending draft.
  useEffect(() => {
    for (const ask of s.asks || []) {
      if (!drafts?.[cardKey(ask)]) continue
      if (ask.status === 'answered' || (ask.kind === 'decision' && ask.status === 'done')) prepare(s.key, cardKey(ask))
    }
  }, [s.asks, s.key, drafts])
  // With nothing left to do only a thin strip stays: the way back to the cards of the past.
  const nothing = !open.length && !untold.length
  if (nothing && !settled.length) return null
  const openCards = open.map((a) => `${cardKey(a)}@${a.ts}`)
  const phone = (document.getElementById('main')?.clientWidth || 0) <= PHONE
  const show = (value: boolean) => {
    if (nothing) {
      setReview(value)
      return setPast(value)
    }
    const { [s.key]: _, ...others } = folds
    const next = Object.fromEntries([...Object.entries(others).slice(-99), ...(value ? [] : [[s.key, openCards]])])
    setFolds(next)
    setOpened(value)
    save(FOLDS, next)
  }
  const width = load(WIDTH, 0)
  const notes = new Map(untold.flatMap((a) => drafts?.[cardKey(a)]?.text?.trim() ? [[cardKey(a), drafts[cardKey(a)].text!.trim()] as const] : []))
  const isPrepared = (ask: Ask) => prepared(ask, drafts)
  const groups = (['todo', 'ask', 'report', 'decision'] as Kind[]).map((kind) => {
    const cards = open.filter((a) => (a.kind || 'ask') === kind)
    if (kind === 'report') cards.sort((a, b) => b.ts - a.ts || b.pos - a.pos)
    const name = { report: 'Reports', todo: 'To do', ask: 'Questions', decision: 'Decisions' }[kind]
    return { kind, cards, name }
  }).filter(({ cards }) => cards.length)
  if (nothing ? !review : isFolded(folds[s.key], openCards, phone && !opened))
    return (
      <button className={'questions-strip' + (narrow ? ' over' : '')} data-tip={nothing ? 'Show the cards you settled or hid' : 'Show cards'} onClick={() => show(true)}>
        {groups.map(({ kind, name, cards }) => <span key={kind} style={{ color: `var(--${kind})` }}>{name} {cards.length}</span>)}
        {nothing ? <span className="past">Past cards {settled.length}</span> : !open.length && 'Not told yet'}
      </button>
    )
  return (
    <section className={'questions' + (narrow ? ' over' : '')} aria-label="Cards" style={width ? ({ '--questions-width': width + 'px' } as CSSProperties) : undefined}>
      <div className="questions-edge" data-tip="Drag to resize. Double click to reset." {...edge} />
      <header>
        <strong>{nothing ? 'Past cards' : open.length ? 'Cards' : 'Not told yet'}</strong>
        <button data-tip="Fold to a thin strip" onClick={() => show(false)}>Fold</button>
      </header>
      <div className="questions-list">
        {groups.map(({ kind, cards, name }) => (
          <section key={kind}>
            <div className="card-heading" style={{ color: `var(--${kind})` }}>
              {name} {cards.length}{cards.some(isPrepared) && ` · ${cards.filter(isPrepared).length} answered`}
              {(kind === 'decision' || kind === 'report') && <button onClick={() => cards.forEach((a) => void seen(s, a))}>All seen</button>}
            </div>
            {cards.map((ask) => (
              <div className={(kind === 'ask' ? 'ask' : 'ask ' + kind) + (isPrepared(ask) ? ' prepared' : '')} key={cardKey(ask)}>
                {isPrepared(ask) && <Prepared />}
                <Text ask={ask} ts={ask.ts * 1000} />
                <Actions s={s} ask={ask} jump={() => {
                  goTo(s, ask)
                  if (narrow) show(false)
                }} />
              </div>
            ))}
          </section>
        ))}
        {untold.map((ask) => (
          <div className={`ask settled ${ask.kind || ''}`} key={cardKey(ask)}>
            <Text ask={ask} ts={ask.ts * 1000} />
            <div className="ask-outcome">Not needed. The agent doesn't know yet</div>
            {notes.has(cardKey(ask)) && <div className="ask-outcome">Your comment: {notes.get(cardKey(ask))}</div>}
            <div className="ask-actions">
              <button data-tip="Put it back on the list" onClick={() => setStatus(s, cardKey(ask), 'open')}>
                Undo
              </button>
              <button data-tip="Take it off this list without telling the agent" onClick={() => setStatus(s, cardKey(ask), 'hidden')}>
                Hide
              </button>
            </div>
          </div>
        ))}
        {settled.length > 0 && (
          <button className="questions-past" aria-expanded={past} data-tip="Cards you settled or hid" onClick={() => setPast(!past)}>
            <Chev open={past} /> {settled.length} settled or hidden
          </button>
        )}
        {past &&
          settled.map((ask) => (
            <div className={`ask settled ${ask.kind || ''}`} key={cardKey(ask)}>
              <Text ask={ask} ts={ask.ts * 1000} />
              <div className="ask-outcome">{outcome(ask)}</div>
              <div className="ask-actions">
                <button data-tip="Show the message where this was asked" onClick={() => goTo(s, ask)}>
                  Go to
                </button>
                <button data-tip="Put it back on the list" onClick={() => setStatus(s, cardKey(ask), 'open')}>
                  Reopen
                </button>
              </div>
            </div>
          ))}
      </div>
      {(untold.length > 0 || open.some((a) => a.kind !== 'decision' && a.kind !== 'report' && a.kind !== 'todo')) && <footer><Send s={s} /></footer>}
    </section>
  )
}
