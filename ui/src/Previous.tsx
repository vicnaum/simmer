import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react'

/** How the chat fetches what comes before the loaded part. */
export type Before = { more: boolean; loading: boolean; error?: string; load: () => void }
/** Stop looking after this many parts of 250 rows: agents can work for days without the user. */
const PARTS = 60
/** Room above the message for the button. */
const GAP = 34

type Box = { top: number; bottom: number }
/** The user's nearest message above the visible part, and whether one is on the screen. */
export function above(prompts: Box[], pane: Box) {
  let index = -1, visible = false
  prompts.forEach((p, i) => {
    if (p.bottom <= p.top) return // hidden
    if (p.bottom <= pane.top + 1) index = i
    else if (p.top < pane.bottom - 1) visible = true
  })
  return { index, visible }
}

/** Jumps to the user's previous message. Shown while none of theirs is on the screen, and after a jump, to go on to the one before. */
export function Previous({ box, before }: { box: RefObject<HTMLDivElement | null>; before: Before }) {
  const [shown, show] = useState(false)
  const [left, look] = useState(0)
  const jumped = useRef<string | undefined>(undefined) // the row jumped to, while it stays where the jump put it
  const now = useRef(before)
  useLayoutEffect(() => {
    now.current = before
  })
  const read = () => {
    const pane = box.current!
    const prompts = [...pane.querySelectorAll<HTMLElement>('.msg.prompt')]
    return { pane, prompts, ...above(prompts.map((p) => p.getBoundingClientRect()), pane.getBoundingClientRect()) }
  }
  useEffect(() => {
    const pane = box.current!
    let frame = 0
    const check = () => {
      frame ||= requestAnimationFrame(() => {
        frame = 0
        const { index, visible, prompts } = read()
        // Rows loaded above change the scroll position, but not where the message sits on the screen.
        const row = jumped.current && prompts.find((p) => p.dataset.scrollRow === jumped.current)
        const stepping = !!row && Math.abs(row.getBoundingClientRect().top - pane.getBoundingClientRect().top - GAP) <= 3
        show((index >= 0 || now.current.more) && (!visible || stepping))
      })
    }
    const stop = () => look(0) // the reader takes over
    const observer = new ResizeObserver(check)
    observer.observe(pane)
    observer.observe(pane.querySelector('.conv-in')!)
    pane.addEventListener('scroll', check)
    pane.addEventListener('wheel', stop, { passive: true })
    check()
    return () => {
      cancelAnimationFrame(frame)
      observer.disconnect()
      pane.removeEventListener('scroll', check)
      pane.removeEventListener('wheel', stop)
    }
  }, [box])
  // Looks in what is loaded, else loads the part before and looks again.
  useEffect(() => {
    if (!left || before.loading) return
    const { pane, prompts, index } = read()
    if (index >= 0) {
      pane.scrollTop += prompts[index].getBoundingClientRect().top - pane.getBoundingClientRect().top - GAP
      jumped.current = prompts[index].dataset.scrollRow
      look(0)
    } else if (before.more && !before.error && left > 1) {
      look(left - 1)
      before.load()
    } else look(0)
  }, [left, before.loading, before.more, before.error])
  if (!shown && !left) return null
  return (
    <button
      className="previous-own"
      data-tip={left ? 'Looking further up. Click to stop' : 'Go up to your previous message'}
      onClick={() => look(left ? 0 : PARTS)}
    >
      {left ? <><span className="control-spinner" aria-hidden="true" /> Looking…</> : '↑ your message'}
    </button>
  )
}
