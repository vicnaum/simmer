import { TellAgent } from './TellAgent'
import { Links, Quote } from './Links'
import { ArchiveDiscussion, DistillLive, useLive } from './Distill'
import { Menu, href, useClock } from './common'
import { cut } from './Edit'
import { leaveSearchHistory } from './controls'
import { historyURL, mergeHistory, searchHref, type HistoryWindow, type SearchTarget } from './search'
import { Bubble } from './Outgoing'
import { reconcile, type Item } from './delivery'
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react'
import { append, conversation, load, save, useStore } from './store'
import { earlier, get } from './stream'
import { resize } from './common'
import { useScroll } from './scroll'
import { Previous, type Before } from './Previous'
import { Dock } from './Dock'
import { Questions } from './Asks'
import { Running, type Child } from './Activity'
import { Messages } from './Messages'
import type { Session, Transcript } from './types'

async function copy(b: HTMLButtonElement) {
  const code = b.parentElement?.querySelector<HTMLElement>('pre code, pre, blockquote')
  const text = code?.tagName === 'BLOCKQUOTE' ? code.innerText.trim() : code?.textContent || ''
  b.disabled = true
  b.textContent = 'Copying…'
  try {
    await navigator.clipboard.writeText(text)
    b.textContent = 'Copied'
    b.classList.add('done')
  } catch (e) {
    b.textContent = 'Copy failed'
    b.dataset.tip = e instanceof Error ? e.message : String(e)
  } finally {
    b.disabled = false
    setTimeout(() => {
      b.textContent = 'Copy'
      b.classList.remove('done')
    }, 1500)
  }
}
function Edge({ side }: { side: 'left' | 'right' }) {
  const props = useMemo(() => resize(side), [side])
  return (
    <button
      className="chat-width-handle"
      data-chat-width={side}
      aria-label={'Resize chat from the ' + side}
      data-tip="Drag to resize chat. Double-click to reset."
      {...props}
    />
  )
}
function ChatFrame({
  sid, box, quoteSid, before, footer, children,
}: {
  sid: string
  box: RefObject<HTMLDivElement | null>
  quoteSid?: string
  /** set where the user's own messages are: offers the way to the previous one */
  before?: Before
  footer?: ReactNode
  children: ReactNode
}) {
  // The open picture and its neighbours, so the arrow keys can step through them.
  const [gallery, setGallery] = useState<{ list: string[]; at: number }>()
  const zoom = gallery ? gallery.list[gallery.at] : ''
  const open = (img: HTMLImageElement) => {
    const scope = img.closest('.conv') ? box.current : document
    const all = Array.from(scope?.querySelectorAll<HTMLImageElement>(
      img.closest('.conv') ? 'img' : 'img[data-act="zoom"]') ?? [])
      .filter((x) => !x.closest('#lightbox, button') && x.src)
      .map((x) => x.src)
    const list = all.filter((src, i) => src !== all[i - 1])
    const at = list.indexOf(img.src)
    setGallery(at < 0 ? { list: [img.src], at: 0 } : { list, at })
  }
  useEffect(() => {
    const keys = (e: KeyboardEvent) => {
      if (!document.getElementById('lightbox')) return
      const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[e.key]
      if (e.key === 'Escape') setGallery(undefined)
      else if (step) setGallery((g) => g && { ...g, at: Math.min(g.list.length - 1, Math.max(0, g.at + step)) })
      else return
      e.preventDefault()
      e.stopPropagation()
    }
    // Pictures outside the conversation (your message bubbles, the input box's attachments) open large too.
    const click = (e: MouseEvent) => {
      const img = (e.target as HTMLElement).closest?.('img[data-act="zoom"]') as HTMLImageElement | null
      if (img && !img.closest('#lightbox, .conv')) open(img)
    }
    window.addEventListener('keydown', keys, true)
    document.addEventListener('click', click)
    return () => {
      window.removeEventListener('keydown', keys, true)
      document.removeEventListener('click', click)
    }
  }, [])
  return (
    <div className="chat-scroll">
      <div
        className="conv"
        ref={box}
        onClick={(e) => {
          const target = e.target as HTMLElement
          if (target.closest('.fpath')) e.preventDefault()
          if (target instanceof HTMLImageElement) open(target)
          if (target instanceof HTMLButtonElement && target.matches('.copy-code')) void copy(target)
        }}
      >
        <div className="conv-in">{children}</div>
      </div>
      <Links sid={sid} />
      {quoteSid && <Quote sid={quoteSid} />}
      {before && <Previous box={box} before={before} />}
      {footer}
      <div className="chat-width-edges">
        <Edge side="left" />
        <Edge side="right" />
      </div>
      {zoom && (
        // Only a click beside the picture closes it: a click on it lets macOS select its text.
        <div id="lightbox" onClick={(e) => e.target === e.currentTarget && setGallery(undefined)}>
          <img alt="image" src={zoom} />
          {gallery && gallery.list.length > 1 && (
            <span className="lightbox-count">
              {gallery.at + 1} / {gallery.list.length}
            </span>
          )}
        </div>
      )}
    </div>
  )
}
type Page = 'initial' | 'before' | 'after'
/** Sits at the end of what is loaded and fetches the next part before the reader gets there.
 *  After an error it waits for a click, so a failing server isn't asked again and again. */
function More({ page, loading, error, load }: { page: 'before' | 'after'; loading: boolean; error?: string; load: () => void }) {
  const mark = useRef<HTMLDivElement>(null)
  const run = useRef(load)
  useLayoutEffect(() => {
    run.current = load
  })
  // Observing anew after every load also continues when the new part didn't fill the screen.
  useEffect(() => {
    if (loading || error) return
    const observer = new IntersectionObserver((seen) => seen.some((x) => x.isIntersecting) && run.current(), {
      root: mark.current!.closest('.conv'),
      rootMargin: '900px 0px',
    })
    observer.observe(mark.current!)
    return () => observer.disconnect()
  }, [loading, error])
  return (
    <div className={'more ' + page} ref={mark} role="status">
      {error ? (
        <>
          <button data-tip="Try loading these messages again" onClick={load}>Retry</button>{' '}
          <span className="control-error">{error}</span>
        </>
      ) : (
        <>
          <span className="control-spinner" aria-hidden="true" /> {page === 'before' ? 'Loading earlier messages…' : 'Loading later messages…'}
        </>
      )}
    </div>
  )
}
const noMatchedItems = new Map<number, Item>()
const noInserts: [] = []
function SearchHistory({ hit, s }: { hit: SearchTarget; s?: Session }) {
  const box = useRef<HTMLDivElement>(null)
  const [view, setView] = useState<HistoryWindow>()
  const [loading, setLoading] = useState<Page>()
  const [error, setError] = useState<{ page: Page; message: string }>()
  const current = useRef<AbortController | null>(null)
  const scroll = useRef<'center' | { top: number; height: number } | undefined>(undefined)
  const centered = useRef<number | undefined>(undefined)
  function center(pane: HTMLElement) {
    const row = pane.querySelector<HTMLElement>('[data-message-hit]')
    if (!row) return
    const { top, height } = row.getBoundingClientRect()
    const offset = (Math.min(height, pane.clientHeight) - pane.clientHeight) / 2
    pane.scrollTop += top - pane.getBoundingClientRect().top + offset
    centered.current = pane.scrollTop
    return row
  }
  async function loadPage(page: Page) {
    if (current.current) return
    const controller = new AbortController()
    current.current = controller
    setLoading(page)
    setError(undefined)
    try {
      const reply = await get<HistoryWindow>(historyURL(hit, page, view),
        AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]))
      if (controller.signal.aborted) return
      if (page === 'initial' || reply.replace) scroll.current = 'center'
      else if (page === 'before' && box.current)
        scroll.current = { top: box.current.scrollTop, height: box.current.scrollHeight }
      setView((existing) => mergeHistory(existing, reply, page))
    } catch (e) {
      if (!controller.signal.aborted)
        setError({ page, message: e instanceof Error ? e.message : 'Could not load messages.' })
    } finally {
      if (current.current === controller) {
        current.current = null
        setLoading(undefined)
      }
    }
  }
  useEffect(() => {
    void loadPage('initial')
    return () => {
      current.current?.abort()
      current.current = null
    }
  }, [])
  useLayoutEffect(() => {
    const pane = box.current
    const action = scroll.current
    scroll.current = undefined
    if (!pane || !action) return
    if (action === 'center') center(pane)?.focus({ preventScroll: true })
    else pane.scrollTop = action.top + pane.scrollHeight - action.height
  }, [view])
  // The cards beside the chat can open after the message was found and make the
  // column narrower: keep it in the middle until the reader scrolls.
  useEffect(() => {
    const pane = box.current!
    const column = pane.querySelector<HTMLElement>('.conv-in')!
    let width = column.clientWidth
    const observer = new ResizeObserver(() => {
      if (column.clientWidth === width) return
      width = column.clientWidth
      if (centered.current !== undefined && Math.abs(pane.scrollTop - centered.current) <= 1) center(pane)
    })
    observer.observe(column)
    return () => observer.disconnect()
  }, [])
  const older = view && (!view.at_latest || (!!s && s.sid !== hit.sid))
  const found = view?.rows.some((r) => r.pos === hit.pos && r.k === (hit.who === 'user' ? 'prompt' : 'text'))
  const more = (page: 'before' | 'after') => (
    <More page={page} loading={!!loading} error={error?.page === page ? error.message : undefined}
      load={() => void loadPage(page)} />
  )
  return (
    <>
      <div className="search-history-bar">
        {older ? 'Older part of the conversation' : 'Search result'} ·{' '}
        <button data-tip="Return to the latest messages and follow new replies" onClick={() => leaveSearchHistory(s)}>
          Jump to latest
        </button>
      </div>
      <ChatFrame sid={hit.sid} box={box} quoteSid={s?.sid} before={{
        more: !!view && view.start > 0, loading: !!loading, error: error?.page === 'before' ? error.message : undefined,
        load: () => void loadPage('before'),
      }} footer={
        <button className="new-messages" onClick={() => leaveSearchHistory(s)}
          data-tip="Return to the latest messages and follow new replies">↓ latest messages</button>}>
        {!view && !error && <div className="empty" role="status">Finding the message…</div>}
        {view && view.start > 0 && more('before')}
        {view && !found && <div className="notice">The indexed message is no longer at this position.</div>}
        {view && (
          <Messages rows={view.rows} inserts={noInserts} matched={noMatchedItems}
            pending={false} blocked={false} busy={false}
            query={new URLSearchParams({ sid: hit.sid }).toString()} hit={hit} />
        )}
        {view && !view.at_latest && more('after')}
        {error?.page === 'initial' && <div className="err-row" role="status">
          {error.message}{' '}
          <button data-tip="Try loading this part of the conversation again" onClick={() => loadPage(error.page)}>
            Retry
          </button>
        </div>}
      </ChatFrame>
    </>
  )
}
type Props = { original?: boolean; sid: string; s?: Session; retry: () => void; searchHit?: SearchTarget }
function TranscriptView({ sid, s, child, open, retry }: { child?: Child; open: (a: Child) => void } & Props) {
  const query = new URLSearchParams({ sid })
  if (child) query.set('agent', child.id)
  if (child?.workflow) query.set('workflow', child.workflow)
  const params = query.toString(),
    key = child ? [sid, child.workflow, child.id].filter(Boolean).join('/') : sid
  const c = useStore((state) => state.conversations[key])
  const dialog = useStore((state) => !!state.data?.dialogs.some((d) => d.sid === sid))
  const parentActivity = useStore((state) => (child ? state.conversations[sid]?.activity : undefined))
  const [reload, setReload] = useState(0)
  // The stream follows the parent. Read the child on entry and when its
  // parent's activity changes, including the final update on completion.
  useEffect(() => {
    if (!child) return
    const controller = new AbortController()
    const end = useStore.getState().conversations[key]?.end
    const suffix = end == null ? '&limit=250' : '&after=' + encodeURIComponent(end)
    get<Transcript>(
      '/api/transcript?' + params + suffix,
      AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]),
    )
      .then((part) => {
        if (!controller.signal.aborted) conversation(key, (old) => append(old, part))
      })
      .catch((e) => {
        if (!controller.signal.aborted)
          conversation(key, (old) => ({
            ...(old || { rows: [], start: null, end: null, generation: 0 }),
            error: e instanceof Error ? e.message : String(e),
          }))
      })
    return () => controller.abort()
  }, [child, key, params, parentActivity, reload])
  const { box, latest } = useScroll(c?.end, c?.start)
  const local = useStore((state) => (child ? undefined : state.local[sid]))
  const records = useStore((state) => (child ? undefined : state.outbox[sid]))
  const pos = useStore((state) => (child ? undefined : state.cuts[sid]?.pos))
  const resumed = pos !== undefined && c?.rows.some((r) => r.k === 'prompt' && r.pos > pos)
  useEffect(() => {
    if (resumed) cut(sid)
  }, [resumed, sid])
  const rows = useMemo(
    () => (pos !== undefined && !resumed ? c?.rows.filter((r) => r.pos < pos) : c?.rows),
    [c?.rows, pos, resumed],
  )
  const { matched, pending } = useMemo(
    () => reconcile(sid, rows || [], local || [], records || []),
    [sid, rows, local, records],
  )
  const live = useLive(sid)
  const inline = !child && s && live?.mode === 'session' ? live : undefined
  const inserts = useMemo(
    () =>
      child
        ? []
        : (c?.distill_history || [])
            .filter((entry) => entry.id !== inline?.id && (!c?.start || entry.end >= Number(c.start)))
            .sort((a, b) => a.start - b.start)
            .map((entry) => ({
              pos: entry.start,
              blocksStopEdit: !!entry.outcome && !entry.rewound && entry.end > entry.start,
              node: <ArchiveDiscussion key={entry.id} entry={entry} sid={sid} />,
            })),
    [c?.distill_history, c?.start, inline?.id, sid, child],
  )
  // Transcript controls depend on eligibility, not traffic counters or pricing.
  const controls = useMemo(() => s, [s?.sid, s?.key, s?.cli, s?.kind, s?.running, s?.status, s?.mod])
  const a = c?.activity
  const picker = useStore((st) => st.picker[sid])
  const delivered = useMemo(() => {
    const latest = [...matched.values(), ...pending]
      .filter((i) => i.state === 'handed' || i.state === 'delivered')
      .sort((x, y) => (x.created || 0) - (y.created || 0))
      .at(-1)
    if (!latest?.created || !rows) return
    const index = rows.findLastIndex((r) => matched.get(r.pos) === latest)
    if (
      index >= 0 &&
      rows
        .slice(index + 1)
        .some((r) =>
          [
            'thinking',
            'tool',
            'result',
            'text',
            'notify',
            'command',
            'command_out',
            'compact',
            'error',
          ].includes(r.k),
        )
    )
      return
    return latest.created
  }, [matched, pending, rows])
  const status = a?.status || s?.status
  const waiting =
    delivered &&
    !dialog &&
    !picker &&
    !a?.in_flight &&
    !(status === 'busy' && !a?.turn_ended) &&
    (a?.turn || 0) <= delivered &&
    status !== 'idle' &&
    status !== 'closed'

  return (
    <ChatFrame
      sid={sid}
      box={box}
      quoteSid={!child ? s?.sid : undefined}
      before={child || !c ? undefined : {
        more: !!c.start, loading: !!c.earlier, error: c.earlierError, load: () => void earlier(key, params),
      }}
      footer={
        <button
          className="new-messages"
          data-tip="Scroll to the latest messages in this conversation"
          ref={latest}
          hidden
          onClick={() => {
            latest.current!.hidden = true
            box.current!.scrollTop = box.current!.scrollHeight
          }}
        >
          ↓ new messages
        </button>
      }
    >
      {c?.error && (
        <div className="err-row">
          {c.error} <button data-tip="Try loading this conversation again" onClick={() => (child ? setReload(reload + 1) : retry())}>Retry</button>
        </div>
      )}
      {!!c?.start && (
        <More page="before" loading={!!c.earlier} error={c.earlierError} load={() => void earlier(key, params)} />
      )}
      {c && (
        <Messages
          inserts={inserts}
          rows={rows || []}
          session={child || live ? undefined : controls}
          matched={matched}
          blocked={!!picker || dialog || s?.status === 'waiting'}
          pending={pending.some((item) => !['failed', 'delivered'].includes(item.state))}
          query={params}
          busy={!child && !!(a?.in_flight || (s?.status === 'busy' && !a?.turn_ended))}
        />
      )}
      {inline && s && <DistillLive key={inline.id} live={inline} s={s} place="chat" />}
      {s && pending.map((item) => <Bubble key={item.id} s={s} item={item} />)}
      {!child &&
        !inline &&
        s?.cli === 'claude' &&
        (waiting && delivered ? (
          <DeliveryWait created={delivered} />
        ) : (
          c && <Running key={a?.turn} a={a} status={s.status} dialog={dialog} open={open} sid={s.kind === 'bg' && s.running ? s.sid : undefined} mod={s.mod} />
        ))}
      {!rows?.length && (!pending.length || !c) && !c?.error && (
        <div className="empty">{c ? 'No messages yet.' : 'Loading the conversation…'}</div>
      )}
    </ChatFrame>
  )
}
function ToolsToggle() {
  const [hidden, setHidden] = useState(() => load('sess.hide-tools', false))
  return (
    <button
      className="tools-toggle"
      aria-label="Hide tools"
      aria-pressed={hidden}
      data-tip={hidden ? 'Show tool calls and thinking' : 'Hide tool calls and thinking'}
      onClick={() => {
        document.body.classList.toggle('hide-tools', !hidden)
        save('sess.hide-tools', !hidden)
        setHidden(!hidden)
      }}
    >
      {hidden ? 'Tools hidden' : 'Tools shown'}
    </button>
  )
}
export function Conversation(props: Props) {
  const current = useStore(
    (st) =>
      props.original &&
      Object.values(st.data?.sessions || {}).find((r) => r.distill_sources?.includes(props.sid)),
  )
  const [child, setChild] = useState<Child>(),
    back = useRef<HTMLAnchorElement>(null),
    restore = useRef<{ top: number; id: string } | null>(null)
  const writable = !!child && !child.workflow && !!props.s?.running && !!props.s.mod
  useLayoutEffect(() => {
    if (props.searchHit) {
      restore.current = null
      setChild(undefined)
    }
  }, [props.searchHit])
  useLayoutEffect(() => {
    if (child) back.current?.focus({ preventScroll: true })
    else if (restore.current) {
      document.querySelector<HTMLElement>('.conv')!.scrollTop = restore.current.top
      document
        .querySelector<HTMLElement>('[data-agent="' + CSS.escape(restore.current.id) + '"]')
        ?.focus({ preventScroll: true })
      restore.current = null
    }
  }, [child])
  return (
    <>
      {child && (
        <div className="subagent-head">
          <a
            href="#"
            ref={back}
            onClick={(e) => {
              e.preventDefault()
              setChild(undefined)
            }}
          >
            ← Back to session
          </a>
          <strong>{child.label}</strong>
          <span>{child.type + (writable ? '' : ' · read-only')}</span>
        </div>
      )}
      <div className="chat-row">
        <div className="chat-column">
          {!child && <ToolsToggle />}
          {props.searchHit ? (
            <SearchHistory key={searchHref(props.searchHit)} hit={props.searchHit} s={props.s} />
          ) : (
            <TranscriptView
              key={child?.id || 'parent'}
              {...props}
              child={child}
              open={(a) => {
                restore.current = { top: document.querySelector('.conv')!.scrollTop, id: a.id }
                setChild(a)
              }}
            />
          )}
        </div>
        {!child && props.s && <Questions key={props.s.key} s={props.s} />}
        {child && writable && <TellAgent key={'tell:' + child.id} sid={props.sid} agent={child.id} />}
        {!child &&
          (props.original ? (
            <div className="dock">
              <div className="sinfo">
                <Menu short />
                <strong>Original conversation</strong>
                <span className="smeta">{props.sid.slice(0, 8)}</span>
                {current && <a href={href(current)}>Back to current session</a>}
              </div>
            </div>
          ) : (
            <Dock s={props.s} />
          ))}
      </div>
    </>
  )
}

function DeliveryWait({ created }: { created: number }) {
  const elapsed = useClock() - created
  return (
    <div className="running-head">
      <strong>
        {elapsed < 120 ? (
          <>
            <span className="activity-spinner" />
            sent · waiting for Claude…
          </>
        ) : (
          'delivered'
        )}
      </strong>
    </div>
  )
}
