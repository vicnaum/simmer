import { get } from './stream'
import { Editable } from './EditMode'
import { Edit } from './Edit'
import { AskParts } from './Asks'
import { FileChip } from './Outgoing'
import { type Item, enqueue } from './delivery'
import type { Session } from './types'
import { memo, useMemo, useState, type ReactNode } from 'react'
import { useStore, resolve } from './store'
import { md, renderPromptText, sentPaths } from './text'
import { collapsePokes, finalAnswers } from './turns'
import { fmtTime } from './format'
import { When } from './common'
import type { ImageRef, Row } from './types'

function image(query: string, im: ImageRef, index: number) {
  const params: Record<string, string> = im.path
    ? { path: im.path }
    : { pos: String(im.pos), i: String(im.i), ...(im.j == null ? {} : { j: String(im.j) }) }
  return (
    <img
      key={index}
      src={'/api/image?' + query + '&' + new URLSearchParams(params)}
      alt="image"
      data-act="zoom"
      loading={im.j == null ? 'eager' : 'lazy'}
    />
  )
}
const CUT = /\n… \[[\d,]+ more characters\]$/

/** The whole answer as Markdown. A long one reaches the page cut short: the rest comes from the conversation file. */
async function fullText(text: string, pos: number, query: string) {
  const cut = text.match(CUT)
  if (!cut || new URLSearchParams(query).get('sid')?.startsWith('codex:')) return text
  const head = text.slice(0, cut.index)
  const { texts } = await get<{ texts: string[] }>('/api/text?' + query + '&pos=' + pos)
  const whole = texts.find((t) => t.startsWith(head))
  if (!whole) throw new Error('This answer is no longer in the conversation file.')
  return whole
}
function CopyReply({ text, pos, query }: { text: string; pos: number; query: string }) {
  const [state, setState] = useState('')
  async function copy() {
    setState('Copying…')
    try {
      const markdown = fullText(text, pos, query)
      // Safari's engine only allows writing while the click lasts: hand it the text as a promise.
      if (typeof ClipboardItem !== 'undefined' && navigator.clipboard.write)
        await navigator.clipboard.write([
          new ClipboardItem({ 'text/plain': markdown.then((t) => new Blob([t], { type: 'text/plain' })) }),
        ])
      else await navigator.clipboard.writeText(await markdown)
      setState('Copied')
    } catch (e) {
      setState('Copy failed: ' + (e instanceof Error ? e.message : String(e)))
    }
    setTimeout(() => setState(''), 1500)
  }
  return (
    <button
      type="button"
      className={'copy-reply' + (state === 'Copied' ? ' done' : '')}
      disabled={state === 'Copying…'}
      data-tip={state.startsWith('Copy failed') ? state : 'Copy this answer as Markdown'}
      onClick={copy}
    >
      {state === 'Copied' ? 'Copied' : 'Copy'}
    </button>
  )
}
/** The session whose own messages these are: subagents' conversations can't be edited. */
function editable(query: string) {
  const q = new URLSearchParams(query)
  const sid = q.get('sid')
  return sid && !sid.startsWith('codex:') && !q.get('agent') ? sid : undefined
}
/** A picture an agent sends. It can be sent in the same step that still draws it: then it isn't there yet. */
function SentPicture({ src, name, path, sent }: { src: string; name: string; path: string; sent: boolean }) {
  const [missing, miss] = useState(false)
  if (missing)
    return sent ? (
      <a href="#" className="attachment-file fpath" data-path={path}>{name}</a>
    ) : (
      <div className="small" role="status">{name} is on its way…</div>
    )
  return <img src={src + (sent ? '&sent=1' : '')} alt={name} data-act="zoom" loading="lazy" onError={() => miss(true)} />
}
function SentFiles({ input, query, sent }: { input: string; query: string; sent: boolean }) {
  const token = useStore((s) => s.token)
  let files: string[] = [],
    caption = ''
  try {
    const call = JSON.parse(input)
    files = sentPaths(call.files)
    if (typeof call.caption === 'string') caption = call.caption
  } catch {
    return null
  }
  if (!files.length) return null
  const sid = new URLSearchParams(query).get('sid')!
  return (
    <>
      {files.map((path, i) => {
        const name = path.split('/').pop()
        return /\.(png|jpe?g|gif|webp)$/i.test(path) ? (
          // The key starts it anew once it has been sent: an earlier try may have found nothing.
          <SentPicture key={i + (sent ? 's' : '')} src={'/api/file-view?' + new URLSearchParams({ sid, path, token })}
            name={name || path} path={path} sent={sent} />
        ) : (
          <a key={i} href="#" className="attachment-file fpath" data-path={path}>
            {name}
          </a>
        )
      })}
      {caption && <div className="sent-caption">{caption}</div>}
    </>
  )
}

type Props = {
  controls?: ReactNode
  item?: Item
  r: Row
  id: string
  query: string
  final: boolean
  newest?: boolean
  result?: Row
  highlight: boolean
}
const Message = memo(function Message({ controls, item, r, id, query, final, newest, result, highlight }: Props) {
  const [open, setOpen] = useState(false)
  const attr = { 'data-scroll-row': id, 'data-message-hit': highlight || undefined, tabIndex: highlight ? -1 : undefined }
  const disclosure = (cls: string) => ({
    ...attr,
    className: cls + (open ? ' open' : ''),
    onClick: () => setOpen(!open),
  })
  const detail = (text?: string) => (
    <div className="think-body" data-scroll-row={id + ':detail'}>
      {text}
    </div>
  )
  switch (r.k) {
    case 'tool': {
      if (r.name === 'SendUserFile')
        return (
          <div {...attr} className="msg sent-card">
            <SentFiles query={query} input={r.input || ''} sent={!!result} />
          </div>
        )
      const images = result?.image_refs || []
      return (
        <>
          <div {...disclosure(result?.error ? 'tool err' : 'tool')}>
            ⏺ <span className="n">{r.name}</span> <span className="s">{r.summary}</span>
            {!result && <span style={{ color: 'var(--faint)' }}> …</span>}
          </div>
          {images.length > 0 && (
            <div className="tool-imgs">
              {images.map((im, i) => image(query, im, i))}
            </div>
          )}
          <div className="tool-detail" data-scroll-row={id + ':detail'}>
            <pre>{r.input}</pre>
            {result && (result.text || !images.length) && (
              <pre>{result.text || (result.images ? '[' + result.images + ' image(s)]' : '(no output)')}</pre>
            )}
          </div>
        </>
      )
    }
    case 'thinking':
      return (
        <>
          <div {...disclosure('think')}>✻ thinking</div>
          {detail(r.text)}
        </>
      )
    case 'poke': {
      const times = r.times!.map(fmtTime)
      return (
        <>
          <div
            {...disclosure('think pokeline')}
            data-tip="Keepalive pings and their short replies (ok / KEEPALIVE: stop)"
          >
            ♨ kept warm{times.length > 1 ? ' ×' + times.length : ''}
            {!!r.stops && (
              <span className="label"> · {r.stops === times.length ? 'all' : r.stops} said stop</span>
            )}{' '}
            <span className="label">· last {times.at(-1)}</span>
          </div>
          {detail(times.join('\n'))}
        </>
      )
    }
    case 'prompt':
      const files = item?.attachments.filter((a) => a.kind === 'file') || []
      const prompt = (text: string, changed: boolean) => (
        <div {...attr} className="msg prompt">
          <div className="bubble">
            <div
              style={{ display: 'contents' }}
              dangerouslySetInnerHTML={{
                __html: renderPromptText(
                  files.length && !changed ? item!.text : text.replace(/\[Image #\d+\]\s*/g, ''),
                  resolve(useStore.getState().data, useStore.getState().selected)?.asks,
                ),
              }}
            />
            {files.map((a, i) => (
              <FileChip key={i} a={a} />
            ))}
            {Array.isArray(r.images) && r.images.map((im, i) => image(query, im, i))}
          </div>
          <div className="label">
            {r.source === 'queued' ? 'queued · ' : ''}
            <When ts={r.ts} className="" />
            {controls}
          </div>
        </div>
      )
      return editable(query) ? (
        <Editable sid={editable(query)!} pos={r.pos} kind="prompt" text={r.text} query={query} show={prompt} />
      ) : (
        prompt(r.text, false)
      )
    case 'text': {
      const answer = (text: string, changed: boolean) => (
        <div {...attr} className={'msg md' + (final ? ' final' : '')}>
          <div className="copy-wrap">
            <CopyReply text={text} pos={r.pos} query={query} />
          </div>
          {r.parts && !changed ? (
            <AskParts parts={r.parts} pos={r.pos} sid={editable(query)} ts={r.ts} />
          ) : (
            <div dangerouslySetInnerHTML={{ __html: md(text) }} />
          )}
          {(final || newest) && <When ts={r.ts} since={newest} className="label answer-when" />}
        </div>
      )
      return editable(query) ? (
        <Editable sid={editable(query)!} pos={r.pos} kind="text" text={r.text} query={query} show={answer} />
      ) : (
        answer(r.text, false)
      )
    }
    case 'peer': {
      const t = r.text || ''
      const from = (t.match(/from="([^"]+)"/) || t.match(/\]\s*([a-z0-9][a-z0-9_-]*)\s*(?:→ you)?:/) || [])[1]
      const body = t
        .replace(/^📨[^\n]*\n?/, '')
        .replace(/<[^>]+>/g, ' ')
        .replace(/\[#[^\]]*\]\s*\[[^\]]*\]\s*/g, '')
        .replace(/\s+/g, ' ')
        .trim()
      return (
        <>
          <div {...disclosure('think peerline')}>
            ✉ {/agent-chat|agent-message/.test(t) ? 'agent-chat' : 'peer message'}
            {from ? ' · ' + from : ''}: <span className="pv">{body.slice(0, 110)}</span>{' '}
            <span className="label">{fmtTime(r.ts)}</span>
          </div>
          {detail(t)}
        </>
      )
    }
    case 'notify':
      return (
        <div {...attr} className="small">
          ⚙ {r.summary}
          {r.status ? ' - ' + r.status : ''}
        </div>
      )
    case 'command':
      return (
        <div {...attr} className="small mono">
          ❯ {r.name} {r.args}
        </div>
      )
    case 'command_out':
      return (
        <div {...attr} className="small mono command-output" style={{ whiteSpace: 'pre-wrap' }}>
          {r.text}
        </div>
      )
    case 'step':
      return (
        <div {...attr} className="divider">
          - {r.text} -
        </div>
      )
    case 'compact':
      return (
        <div {...attr} className="divider">
          - context compacted -
        </div>
      )
    case 'error':
      return (
        <div {...attr} className="err-row">
          {r.text}
          {controls}
        </div>
      )
    default:
      return null
  }
})

export const Messages = memo(function Messages({
  rows,
  inserts,
  scope,
  session,
  matched,
  pending,
  blocked,
  query,
  busy,
  hit,
}: {
  rows: Row[]
  scope?: string
  inserts: { pos: number; node: ReactNode; blocksStopEdit?: boolean }[]
  session?: Session
  matched: Map<number, Item>
  pending: boolean
  blocked: boolean
  query: string
  busy: boolean
  hit?: { pos: number; who: 'user' | 'assistant' }
}) {
  const display = useMemo(() => collapsePokes(rows), [rows])
  const last = rows.findLast(
    (r) => r.api_error || ['prompt', 'peer', 'text', 'tool', 'thinking'].includes(r.k),
  )
  const latest = rows.findLast((r) => r.k === 'prompt')
  const finals = finalAnswers(rows, busy)
  const newest = display.findLast((r) => r.k === 'text') // not a hidden reply to a keepalive ping
  const highlighted = hit && display.find((r) => r.pos === hit.pos && r.k === (hit.who === 'user' ? 'prompt' : 'text'))
  const results = new Map(rows.filter((r) => r.k === 'result').map((r) => [r.id, r]))
  const seen = new Map<string, number>(),
    list: ReactNode[] = []
  let group: ReactNode[] = [],
    groupId = ''
  function flush() {
    if (group.length)
      list.push(
        <div className="tools" key={'tools' + groupId} data-tool-group={groupId}>
          {group}
        </div>,
      )
    group = []
  }
  let index = 0
  for (const r of display) {
    while (index < inserts.length && inserts[index].pos <= r.pos) {
      flush()
      list.push(inserts[index++].node)
    }
    if (r.k === 'result' || (r.k === 'thinking' && !r.text?.trim())) continue
    const base = JSON.stringify([scope, r.k, r.id || [r.pos, r.ts]])
    const count = seen.get(base) || 0
    seen.set(base, count + 1)
    const id = base + ':' + count
    const node = (
      <Message
        key={id}
        id={id}
        r={r}
        item={matched.get(r.pos)}
        highlight={r === highlighted}
        controls={
          session && r.k === 'prompt' ? (
            <Edit
              s={session}
              blocked={blocked}
              pos={r.pos}
              latest={latest === r && !inserts.some((entry) => entry.blocksStopEdit && entry.pos > r.pos)}
            />
          ) : session &&
            r === last &&
            r.api_error &&
            !blocked &&
            !pending &&
            session.cli === 'claude' &&
            session.status !== 'busy' &&
            (!session.running || session.kind === 'bg') ? (
            <div className="error-actions">
              {(() => {
                // After "Prompt is too long" and a slim, a bare "continue" leaves Claude guessing why its context changed.
                const tooLong = /prompt is too long/i.test(r.text || '') && !!session.window
                const slimmed = tooLong && session.ctx < session.window! * 0.9
                // Still full: to continue would only bring the same error again.
                if (tooLong && !slimmed) return <>
                  <button className="primary" data-tip="Make room first: a smaller copy of this session, then continue in it"
                    onClick={() => useStore.setState({ slim: session.sid })}>Slim…</button>
                  <span className="small">There is no room left to continue. After the slim, Continue appears here.</span>
                </>
                const text = slimmed
                  ? 'You ran out of context in the middle of the task, so I slimmed this session: older tool output and thinking are gone. Please continue where you left off.'
                  : 'continue'
                return (
                  <button
                    data-tip={slimmed ? 'Tell the agent it ran out of context and was slimmed, and to continue' : 'Ask the agent to continue from its last response'}
                    onClick={() => enqueue(session, text)}
                  >
                    Continue
                  </button>
                )
              })()}
            </div>
          ) : undefined
        }
        query={query}
        final={finals.has(r.pos)}
        newest={r === newest}
        result={r.k === 'tool' ? results.get(r.id) : undefined}
      />
    )
    if (r.k === 'tool' && r.name !== 'SendUserFile') {
      if (!group.length) groupId = id
      group.push(node)
    } else {
      flush()
      list.push(node)
    }
  }
  flush()
  while (index < inserts.length) list.push(inserts[index++].node)
  return list
})
