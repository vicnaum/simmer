import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { fmtTime } from './format'
import { leadWithMatch, searchHref, type SearchHit, type SearchReply } from './search'
import { get } from './stream'
import { useStore } from './store'

type ResultState = { query: string; results: SearchHit[]; error?: string }
type TextState = ResultState & { indexing?: SearchReply['indexing'] }
const blank: ResultState = { query: '', results: [] }

function searchURL(query: string, mode: 'text' | 'meaning') {
  return '/api/search?' + new URLSearchParams({ q: query, mode, limit: '30' })
}

const HitRow = memo(function HitRow({ hit }: { hit: SearchHit }) {
  const session = useStore((state) => state.data?.sessions[hit.key] || state.data?.sessions[hit.sid])
  const project = useStore((state) => session && state.data?.projects[session.cwd]?.name)
  const title = session?.title || hit.sid.replace(/^codex:/, '').slice(0, 8)
  const date = hit.ts && fmtTime(hit.ts)
  return (
    <a className="conversation-hit" href={searchHref(hit)} data-search-result
      data-tip={'Open this message in ' + title}>
      <span className="search-hit-heading">
        <span className="search-hit-title">{title}</span>
        {hit.more > 0 && <span className="search-hit-more" data-tip={hit.more + ' more matches in this conversation'}>+{hit.more}</span>}
      </span>
      {(project || date) && <span className="search-hit-meta">{[project, date].filter(Boolean).join(' · ')}</span>}
      <span className="search-hit-snippet" data-tip={hit.snippet.map((part) => part.t).join('')}>
        {leadWithMatch(hit.snippet).map(({ t, hit: match }, index) => match ? <mark key={index}>{t}</mark> : t)}
      </span>
    </a>
  )
})

function MeaningProgress({ started, cancel }: { started: number; cancel: () => void }) {
  const [seconds, setSeconds] = useState(0)
  useEffect(() => {
    const update = () => setSeconds(Math.floor((performance.now() - started) / 1000))
    update()
    const timer = setInterval(update, 1000)
    return () => clearInterval(timer)
  }, [started])
  return (
    <div className="search-meaning meaning-progress">
      <span className="control-spinner" aria-hidden="true" />
      <span role="status">Searching by meaning…</span>
      <time>{seconds} s</time>
      <button data-tip="Cancel this meaning search and keep the text results" onClick={cancel}>Cancel</button>
    </div>
  )
}

export const SearchResults = memo(function SearchResults() {
  const q = useStore((state) => state.query.trim())
  const textQuery = Array.from(q).length >= 3 ? q : ''
  const [text, setText] = useState<TextState>(blank)
  const [semantic, setSemantic] = useState<ResultState>(blank)
  const [available, setAvailable] = useState(false)
  const [meaningStarted, setMeaningStarted] = useState<number>()
  const meaning = useRef<AbortController | null>(null)
  const cancelMeaning = useCallback(() => {
    meaning.current?.abort()
    meaning.current = null
    setMeaningStarted(undefined)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const current = () => !controller.signal.aborted &&
      (!textQuery || useStore.getState().query.trim() === textQuery)
    async function read() {
      try {
        const reply = await get<SearchReply>(
          searchURL(textQuery, 'text'),
          AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]),
        )
        if (!current()) return
        setAvailable(reply.meaning)
        if (textQuery) setText({ query: textQuery, results: reply.results, indexing: reply.indexing })
        if (reply.indexing && textQuery) timer = setTimeout(read, 2500)
      } catch {
        if (current() && textQuery)
          setText({ query: textQuery, results: [], error: 'Conversation search is unavailable.' })
      }
    }
    timer = setTimeout(read, textQuery ? 200 : 0)
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [textQuery])

  useEffect(() => {
    const unsubscribe = useStore.subscribe((state, last) => {
      if (state.query.trim() !== last.query.trim()) {
        cancelMeaning()
        setText(blank)
        setSemantic(blank)
      }
    })
    return () => {
      unsubscribe()
      meaning.current?.abort()
      meaning.current = null
    }
  }, [cancelMeaning])

  const searchMeaning = useCallback(async () => {
    if (!q || !available || meaning.current) return
    const controller = new AbortController()
    meaning.current = controller
    const current = () => meaning.current === controller && useStore.getState().query.trim() === q
    setMeaningStarted(performance.now())
    setSemantic(blank)
    try {
      const result = await get<SearchReply>(
        searchURL(q, 'meaning'),
        AbortSignal.any([controller.signal, AbortSignal.timeout(70000)]),
      )
      if (current()) {
        setAvailable(result.meaning)
        setSemantic({ query: q, results: result.results })
      }
    } catch {
      if (current()) setSemantic({ query: q, results: [], error: 'Search by meaning is unavailable.' })
    } finally {
      if (meaning.current === controller) {
        meaning.current = null
        setMeaningStarted(undefined)
      }
    }
  }, [q, available])

  useEffect(() => {
    function key(e: KeyboardEvent) {
      if (e.target instanceof HTMLElement && e.target.id === 'q' &&
          e.metaKey && !e.shiftKey && !e.ctrlKey && !e.altKey &&
          e.key === 'Enter' && !e.isComposing && q && available) {
        e.preventDefault()
        void searchMeaning()
      }
    }
    document.addEventListener('keydown', key)
    return () => document.removeEventListener('keydown', key)
  }, [q, available, searchMeaning])

  if (!q) return null
  const lexical = text.query === q ? text : undefined
  const related = semantic.query === q ? semantic : undefined
  const seen = new Set(lexical?.results.map((hit) => hit.key))
  const extra = related?.results.filter((hit) => !seen.has(hit.key)) || []
  const progress = lexical?.indexing
  return (
    <>
      {textQuery && (
        <section className="search-conversations" aria-label="In conversations">
          <h2 className="side-label recent-label">In conversations</h2>
          {progress && (
            <p className="search-note" role="status">
              Indexing conversations{progress.total ? ' · ' + progress.done + ' of ' + progress.total : '…'}
            </p>
          )}
          {lexical?.error && <p className="search-note" role="status">{lexical.error}</p>}
          {lexical?.results.map((hit) => <HitRow key={hit.key} hit={hit} />)}
          {lexical && !lexical.results.length && !progress && !lexical.error &&
            <p className="search-note">No matching messages.</p>}
        </section>
      )}
      {extra.length > 0 && (
        <section className="search-conversations" aria-label="Matches by meaning">
          <h2 className="side-label recent-label">By meaning</h2>
          {extra.map((hit) => <HitRow key={hit.key} hit={hit} />)}
        </section>
      )}
      {related && !extra.length && (
        <p className="search-note" role="status">{related.error || 'No additional matches by meaning.'}</p>
      )}
      {meaningStarted !== undefined ? (
        <MeaningProgress started={meaningStarted} cancel={cancelMeaning} />
      ) : available && (
        <button className="more-line search-meaning"
          data-tip="Find messages about this topic, even when they use different words (⌘Enter)"
          onClick={searchMeaning}>
          Search by meaning
        </button>
      )}
    </>
  )
})
