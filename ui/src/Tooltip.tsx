import { useEffect, useRef } from 'react'

const gap = 8

function target(node: EventTarget | null) {
  return node instanceof Element ? node.closest<HTMLElement>('[data-tip]') : null
}

export function Tooltip() {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const tip = ref.current!
    let anchor: HTMLElement | null = null
    let timer: ReturnType<typeof setTimeout> | undefined
    let shown = false
    let last = -Infinity
    let previousDescription: string | null = null
    const observer = new MutationObserver(() => {
      if (shown) show()
    })
    function hide() {
      clearTimeout(timer)
      observer.disconnect()
      if (shown) {
        tip.hidePopover()
        if (previousDescription === null) anchor?.removeAttribute('aria-describedby')
        else anchor?.setAttribute('aria-describedby', previousDescription)
        last = performance.now()
      }
      anchor = null
      shown = false
    }
    function show() {
      if (!anchor?.isConnected) return hide()
      const text = anchor.dataset.tip?.trim()
      if (!text) return hide()
      tip.textContent = text
      if (!shown) {
        previousDescription = anchor.getAttribute('aria-describedby')
        anchor.setAttribute('aria-describedby', [previousDescription, tip.id].filter(Boolean).join(' '))
        tip.showPopover()
        shown = true
        observer.observe(anchor, { attributes: true, attributeFilter: ['data-tip'] })
      }
      const rect = anchor.getBoundingClientRect()
      const { offsetWidth: width, offsetHeight: height } = tip
      const x = Math.max(gap, Math.min(innerWidth - width - gap, rect.left + (rect.width - width) / 2))
      const above = rect.top - height - gap
      const y = above >= gap ? above : Math.min(innerHeight - height - gap, rect.bottom + gap)
      tip.style.left = x + 'px'
      tip.style.top = Math.max(gap, y) + 'px'
    }
    function enter(el: HTMLElement | null) {
      if (el === anchor) return
      hide()
      if (!el || !el.dataset.tip?.trim()) return
      anchor = el
      if (performance.now() - last < 650) show()
      else timer = setTimeout(show, 400)
    }
    const over = (e: PointerEvent) => {
      if (e.pointerType !== 'touch') enter(target(e.target))
    }
    const out = (e: PointerEvent) => {
      if (anchor && !anchor.contains(e.relatedTarget as Node)) hide()
    }
    // A field is focused to type in it: its tip would cover what appears below (search results, menus).
    const focus = (e: FocusEvent) => {
      const el = e.target as HTMLElement
      enter(el.matches?.('input,textarea') ? null : target(el))
    }
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') hide()
    }
    document.addEventListener('pointerover', over, true)
    document.addEventListener('pointerout', out, true)
    document.addEventListener('focusin', focus, true)
    document.addEventListener('focusout', hide, true)
    document.addEventListener('pointerdown', hide, true)
    document.addEventListener('click', hide, true)
    document.addEventListener('keydown', key, true)
    document.addEventListener('input', hide, true)
    window.addEventListener('scroll', hide, true)
    window.addEventListener('resize', hide)
    return () => {
      hide()
      document.removeEventListener('pointerover', over, true)
      document.removeEventListener('pointerout', out, true)
      document.removeEventListener('focusin', focus, true)
      document.removeEventListener('focusout', hide, true)
      document.removeEventListener('pointerdown', hide, true)
      document.removeEventListener('click', hide, true)
      document.removeEventListener('keydown', key, true)
      document.removeEventListener('input', hide, true)
      window.removeEventListener('scroll', hide, true)
      window.removeEventListener('resize', hide)
    }
  }, [])
  return <div id="sess-tooltip" ref={ref} popover="manual" role="tooltip" />
}
