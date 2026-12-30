import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { notice, post, delay, failure } from './actions'
import { useStore } from './store'
import { md } from './text'
type Resolved = { path: string; kind: string; parent?: string; uncertain?: boolean; searching?: boolean }
type Preview = Resolved & { text?: string; url: string }
const isPage = (path: string) => /\.html?$/i.test(path)
const absolute = (path: string) => /^(?:\/|~(?:\/|$))/.test(path)
function request(sid: string, a: HTMLAnchorElement) {
  const path = a.dataset.path!,
    base = decodeURIComponent(a.dataset.base || '')
  const bases = new Set<string>()
  if (!base && !absolute(path))
    for (const other of a.closest('.msg')?.querySelectorAll<HTMLAnchorElement>('.fpath[data-path]') || []) {
      const p = other.dataset.path!
      if (!absolute(p) || (other.parentElement?.matches('.path-segments') && other.nextElementSibling))
        continue
      bases.add(other.dataset.directory && !p.endsWith('/') ? p + '/' : p)
      if (bases.size === 32) break
    }
  return {
    sid,
    path: base && !absolute(path) ? base + '/' + path : path,
    directory: a.dataset.directory === 'true',
    extra_bases: [...bases],
  }
}
async function resolve(sid: string, a: HTMLAnchorElement, live: () => boolean, searching?: () => void) {
  const body = request(sid, a)
  while (live()) {
    const r = await post<Resolved>('resolve-path', body)
    if (!live()) return
    if (!r.searching) return r
    searching?.()
    await delay(500)
  }
}
export function Links({ sid }: { sid: string }) {
  const token = useStore((st) => st.token)
  const [stack, setStack] = useState<Preview[]>([]),
    [raw, toggle] = useState(false),
    [note, set] = useState(''),
    [busy, lock] = useState('')
  const preview = stack.at(-1),
    dialog = useRef<HTMLDialogElement>(null),
    bar = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    if (preview && dialog.current && !dialog.current.open) dialog.current.showModal()
  }, [preview])
  useEffect(() => {
    let hover: HTMLAnchorElement | undefined,
      timer = 0,
      current = 0,
      live = true
    const cache = new Map<string, string>()
    const clear = () => {
      clearTimeout(timer)
      hover = undefined
      if (bar.current) bar.current.hidden = true
    }
    function over(e: PointerEvent) {
      const a = (e.target as Element).closest<HTMLAnchorElement>('.conv a[href]')
      if (!a || hover === a || e.pointerType === 'touch') return
      clear()
      hover = a
      const path = a.dataset.path,
        key = path && JSON.stringify(request(sid, a))
      function paint(value?: string) {
        if (hover !== a || !bar.current) return
        bar.current.hidden = false
        bar.current.textContent = path ? (value && value !== path ? path + ' → ' + value : path) : a.href
      }
      paint(key ? cache.get(key) : undefined)
      if (key && !cache.has(key))
        timer = window.setTimeout(
          () =>
            resolve(sid, a, () => hover === a && a.isConnected)
              .then((r) => {
                if (r?.path) {
                  cache.set(key, r.path)
                  paint(r.path)
                }
              })
              .catch(() => {}),
          150,
        )
    }
    const out = (e: PointerEvent) => {
      if (hover && !hover.contains(e.relatedTarget as Node)) clear()
    }
    async function copyMail(mail: HTMLElement) {
      let note = 'Copied'
      try {
        await navigator.clipboard.writeText(mail.dataset.mail!)
      } catch {
        note = 'Could not copy'
      }
      let status = mail.nextElementSibling as HTMLElement | null
      if (!status?.matches('.path-link-status')) mail.after((status = document.createElement('span')))
      status.className = 'path-link-status small'
      status.setAttribute('role', 'status')
      status.textContent = ' ' + note
      setTimeout(() => status!.remove(), 1500)
    }
    function key(e: KeyboardEvent) {
      const mail = e.key === 'Enter' && (e.target as Element).closest<HTMLElement>('.mail[data-mail]')
      if (mail) void copyMail(mail)
    }
    async function click(e: MouseEvent) {
      const mail = (e.target as Element).closest<HTMLElement>('.mail[data-mail]')
      if (mail) return copyMail(mail)
      const a = (e.target as Element).closest<HTMLAnchorElement>('a.fpath[data-path]')
      if (!a || a.closest('.subagent-head')) return
      e.preventDefault()
      if (a.ariaDisabled === 'true') return
      const id = ++current,
        group = a.closest('.path-segments') || a
      const active = () => live && current === id && a.isConnected
      const source = !!a.dataset.source // set only during the click of 'Show source'
      let status = group.nextElementSibling as HTMLElement | null
      if (!status?.matches('.path-link-status')) {
        status = document.createElement('span')
        group.after(status)
      }
      status.className = 'path-link-status small'
      status.setAttribute('role', 'status')
      status.textContent = ' Opening…'
      a.ariaDisabled = 'true'
      try {
        const r = await resolve(sid, a, active, () => {
          status!.textContent = ' Searching…'
        })
        if (!r) return
        if (r.kind === 'missing') {
          a.classList.add('fpath-missing')
          status.textContent = r.uncertain ? ' Not found' : ' Not created yet'
          if (r.parent) {
            status.append(' - parent folder: ' + r.parent + ' ')
            const button = document.createElement('button')
            button.textContent = 'Open parent'
            button.onclick = async () => {
              button.disabled = true
              try {
                await post('reveal', { path: r.parent })
                button.textContent = 'Revealed'
              } catch (e) {
                button.textContent = failure(e)
              } finally {
                button.disabled = false
              }
            }
            status.append(button)
          }
        } else if (r.kind !== 'dir' && isPage(r.path) && !source) {
          await post('reveal', { path: r.path, browser: true })
          status.textContent = ' Opened in browser '
          if (r.kind !== 'other') {      // too large for the preview: no source to show
            const button = document.createElement('button')
            button.textContent = 'Show source'
            button.onclick = () => {
              a.dataset.source = '1'
              a.click()
              delete a.dataset.source
            }
            status.append(button)
          }
        } else if (['dir', 'other'].includes(r.kind)) {
          const result = await post<{ note?: string }>('reveal', { path: r.path })
          status.textContent = ' ' + (result.note || 'Revealed in Finder')
        } else {
          const url = '/api/file-view?' + new URLSearchParams({ sid, path: r.path, token })
          let text: string | undefined
          if (!['image', 'pdf'].includes(r.kind)) {
            const res = await fetch(url, { signal: AbortSignal.timeout(15000) })
            if (!res.ok) throw Error('Preview failed (' + res.status + ')')
            text = await res.text()
          }
          if (!active()) return
          status.remove()
          clear()
          set('')
          toggle(false)
          setStack((previous) => [...previous, { ...r, url, text }])
        }
      } catch (e) {
        status.className = 'path-link-status control-error'
        status.textContent = ' ' + failure(e)
      } finally {
        a.removeAttribute('aria-disabled')
        if (status.isConnected && current !== id) status.remove()
      }
    }
    document.addEventListener('pointerover', over)
    document.addEventListener('pointerout', out)
    document.addEventListener('click', click)
    document.addEventListener('keydown', key)
    return () => {
      live = false
      clear()
      document.removeEventListener('pointerover', over)
      document.removeEventListener('pointerout', out)
      document.removeEventListener('click', click)
      document.removeEventListener('keydown', key)
    }
  }, [sid, token])
  async function perform(action: string) {
    if (!preview || busy) return
    lock(action)
    set('')
    try {
      if (action === 'copy') {
        await navigator.clipboard.writeText(preview.path)
        set('Copied')
      } else if (action === 'browser') {
        await post('reveal', { path: preview.path, browser: true })
        set('Opened in browser')
      } else if (action === 'open') {
        await post('reveal', { path: preview.path, open: true })
        set('Opened')
      } else {
        await post('reveal', { path: preview.path })
        set('Revealed')
      }
    } catch (e) {
      set(failure(e))
    } finally {
      lock('')
    }
  }
  return (
    <>
      <div className="link-hover-status" ref={bar} hidden />
      {preview && (
        <dialog id="path-preview" className="path-preview-dialog" ref={dialog} onCancel={() => setStack([])}>
          <div className="path-preview-head">
            {stack.length > 1 && (
              <button
                data-tip="Return to the previous file preview"
                onClick={() => {
                  setStack(stack.slice(0, -1))
                  toggle(false)
                  set('')
                }}
              >
                ← Back
              </button>
            )}
            <span className="path-preview-title" id="path-preview-title" data-tip={preview.path}>
              {preview.path}
            </span>
            {preview.kind === 'markdown' && (
              <button data-tip={raw ? 'Display formatted Markdown' : 'Display the source text'} onClick={() => toggle(!raw)}>{raw ? 'Rendered' : 'Raw'}</button>
            )}
            {isPage(preview.path) && (
              <button data-tip="Open this page in your default browser" disabled={!!busy} onClick={() => perform('browser')}>
                {busy === 'browser' ? 'Opening…' : 'Open in browser'}
              </button>
            )}
            <button data-tip="Open it in its usual app, for example to zoom in. Code and scripts open in the text editor"
              disabled={!!busy} onClick={() => perform('open')}>
              {busy === 'open' ? 'Opening…' : 'Open'}
            </button>
            <button data-tip="Copy the full file path to the clipboard" disabled={!!busy} onClick={() => perform('copy')}>
              {busy === 'copy' ? 'Copying…' : 'Copy path'}
            </button>
            <button data-tip="Open the parent folder and select this file" disabled={!!busy} onClick={() => perform('reveal')}>
              {busy === 'reveal' ? 'Opening…' : 'Show in Finder'}
            </button>
            <button data-tip="Return to the conversation (Esc)" onClick={() => setStack([])}>Close</button>
          </div>
          {note && <span role="status">{note}</span>}
          <div
            id="path-preview-body"
            key={preview.path}
            className={'path-preview-body ' + (preview.kind === 'pdf' ? 'path-pdf' : '')}
          >
            {preview.kind === 'image' ? (
              <img src={preview.url} alt={preview.path} />
            ) : preview.kind === 'pdf' ? (
              <iframe title="PDF preview" src={preview.url} />
            ) : preview.kind === 'markdown' && !raw ? (
              <div
                className="md"
                dangerouslySetInnerHTML={{
                  __html: md(preview.text || '', preview.path.slice(0, preview.path.lastIndexOf('/'))),
                }}
              />
            ) : (
              <ol className="path-lines">
                {preview.text?.split('\n').map((line, i) => (
                  <li key={i}>{line || '\u200b'}</li>
                ))}
              </ol>
            )}
          </div>
        </dialog>
      )}
    </>
  )
}
export function quoteText(text: string) {
  return (
    text
      .trimEnd()
      .slice(0, 20000)
      .replace(/[\uD800-\uDBFF]$/, '')
      .trimEnd()
      .split(/\r\n?|\n/)
      .map((line) => (line.trim() ? '> ' + line : '>'))
      .join('\n') + '\n\n'
  )
}
function revealQuoteCaret(t: HTMLTextAreaElement) {
  if (!t.isConnected) return
  const mirror = t.previousElementSibling as HTMLElement | null
  if (!mirror || mirror.hidden) return
  const index = t.value.slice(0, t.selectionStart).split('\n').length - 1
  const line = mirror.children[index] as HTMLElement | undefined
  if (!line) return
  const { lineHeight, paddingTop, paddingBottom } = getComputedStyle(t)
  const min = line.offsetTop + parseFloat(lineHeight) + parseFloat(paddingBottom) - t.clientHeight
  t.scrollTop = Math.min(line.offsetTop - parseFloat(paddingTop), Math.max(min, t.scrollTop))
  mirror.scrollTop = t.scrollTop
}
export function Quote({ sid }: { sid: string }) {
  const [value, set] = useState<{ text: string; x: number; y: number }>()
  useEffect(() => {
    function surface(node: Node | null) {
      const el = node instanceof Element ? node : node?.parentElement
      if (el && !el.closest('.card,button,input,textarea,select,[contenteditable]'))
        return el
          .closest('.msg.prompt .bubble,.msg.md,.tools .tool,.tool-detail pre,.command-output')
          ?.closest('.conv')
    }
    function selection() {
      const sel = document.getSelection()
      if (
        !sel?.rangeCount ||
        sel.isCollapsed ||
        !surface(sel.anchorNode) ||
        surface(sel.anchorNode) !== surface(sel.focusNode) ||
        !document.querySelector('#input:enabled:not([readonly])')
      ) {
        set(undefined)
        return
      }
      const text = sel.toString()
      if (!text.trim()) return
      // Never on the right-click itself: that keeps the browser's own menu (Copy, Copy Link, Look Up).
      // A right-click on a Mac also selects the word under the pointer, so the button shows above it as usual.
      const rect = sel.getRangeAt(0).getBoundingClientRect()
      set({
        text,
        x: Math.max(4, Math.min(innerWidth - 88, rect.right - 36)),
        y: Math.max(4, Math.min(innerHeight - 36, rect.top - 32)),
      })
    }
    const hide = () => set(undefined)
    const escape = (e: KeyboardEvent) => {
      if (e.key === 'Escape') hide()
    }
    document.addEventListener('selectionchange', selection)
    document.addEventListener('contextmenu', selection)
    window.addEventListener('scroll', hide, true)
    document.addEventListener('keydown', escape)
    return () => {
      document.removeEventListener('selectionchange', selection)
      document.removeEventListener('contextmenu', selection)
      window.removeEventListener('scroll', hide, true)
      document.removeEventListener('keydown', escape)
    }
  }, [])
  if (!value) return null
  return (
    <button
      className="quote-selection"
      data-tip="Put the selected text into your draft as a quote"
      style={{ left: value.x, top: value.y }}
      onMouseDown={(e) => e.preventDefault()}
      onClick={() => {
        const t = document.querySelector<HTMLTextAreaElement>('#input:enabled:not([readonly])')
        if (!t) return
        const prefix = t.selectionStart && t.value[t.selectionStart - 1] !== '\n' ? '\n' : ''
        document.getSelection()?.removeAllRanges()
        t.focus({ preventScroll: true })
        t.setRangeText(prefix + quoteText(value.text), t.selectionStart, t.selectionEnd, 'end')
        t.dispatchEvent(new Event('input', { bubbles: true }))
        requestAnimationFrame(() => revealQuoteCaret(t))
        if (value.text.trimEnd().length > 20000)
          notice(sid, 'The selection was shortened to fit in the composer.')
        set(undefined)
      }}
    >
      Quote
    </button>
  )
}
