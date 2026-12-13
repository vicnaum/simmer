import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

// The browser's own "Copy Image" also puts the local address on the clipboard, and some apps paste
// that instead of the picture. This copies the picture only.
function png(img: HTMLImageElement) {
  return new Promise<Blob>((resolve, reject) => {
    const canvas = document.createElement('canvas')
    canvas.width = img.naturalWidth
    canvas.height = img.naturalHeight
    canvas.getContext('2d')!.drawImage(img, 0, 0)
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('empty image'))), 'image/png')
  })
}
export function ImageMenu() {
  const [at, set] = useState<{ img: HTMLImageElement; x: number; y: number }>()
  const [state, setState] = useState('')
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const show = (e: MouseEvent) => {
      const img = e.target
      if (!(img instanceof HTMLImageElement) || !img.naturalWidth) return
      e.preventDefault()
      setState('')
      set({ img, x: e.clientX, y: e.clientY })
    }
    document.addEventListener('contextmenu', show)
    return () => document.removeEventListener('contextmenu', show)
  }, [])
  useLayoutEffect(() => {
    const el = ref.current
    if (!at || !el) return
    el.style.left = Math.max(8, Math.min(innerWidth - el.offsetWidth - 8, at.x)) + 'px'
    el.style.top = Math.max(8, Math.min(innerHeight - el.offsetHeight - 8, at.y)) + 'px'
  }, [at])
  useEffect(() => {
    if (!at) return
    const close = () => set(undefined)
    const outside = (e: Event) => {
      if (!ref.current?.contains(e.target as Node)) close()
    }
    const key = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      e.stopPropagation()
      close()
    }
    document.addEventListener('keydown', key, true)
    document.addEventListener('pointerdown', outside, true)
    window.addEventListener('scroll', outside, true)
    window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('keydown', key, true)
      document.removeEventListener('pointerdown', outside, true)
      window.removeEventListener('scroll', outside, true)
      window.removeEventListener('resize', close)
    }
  }, [at])
  if (!at) return null
  async function copy() {
    const current = at!
    setState('Copying…')
    try {
      // The promise goes in directly: WebKit only allows this write during the click itself.
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': png(current.img) })])
      setState('Copied')
      setTimeout(() => set((now) => (now === current ? undefined : now)), 700)
    } catch (e) {
      setState('Could not copy: ' + (e instanceof Error ? e.message : String(e)))
    }
  }
  return createPortal(
    <div id="ctxmenu" className="ctxmenu" ref={ref}>
      <button disabled={state === 'Copying…'} onClick={copy} data-tip="Copy the picture itself, to paste it anywhere">
        {state || 'Copy image'}
      </button>
    </div>,
    // Everything outside an open modal dialog is inert, so the menu has to live inside it.
    at.img.closest('dialog') || document.body,
  )
}
