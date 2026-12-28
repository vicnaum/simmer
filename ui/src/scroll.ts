import { useLayoutEffect, useRef } from 'react'

// Keep the row at the lower edge in place when earlier messages or late images
// change the height above it. A reader at the end follows incoming messages.
export function useScroll(end?: string | number | null, start?: string | number | null) {
  const box = useRef<HTMLDivElement>(null),
    latest = useRef<HTMLButtonElement>(null)
  const pinned = useRef(true)
  const last = useRef(end)
  const settle = useRef<() => void>(undefined)
  useLayoutEffect(() => {
    const el = box.current!,
      column = el.querySelector<HTMLElement>('.conv-in')!,
      jump = latest.current!
    let top = 0,
      width = column.clientWidth,
      height = el.clientHeight,
      content = el.scrollHeight
    let row: HTMLElement | undefined,
      offset = 0
    function remember() {
      top = el.scrollTop
      pinned.current = content - height - top <= 2
      row = undefined
      if (pinned.current) {
        jump.hidden = true
        return
      }
      const edge = el.getBoundingClientRect().bottom
      for (const node of column.querySelectorAll<HTMLElement>('[data-scroll-row]')) {
        const rect = node.getBoundingClientRect()
        if (!rect.height) continue
        if (rect.top >= edge) break
        row = node
        offset = edge - rect.top
        if (rect.bottom >= edge) break
      }
    }
    function sync() {
      const w = column.clientWidth,
        h = el.clientHeight,
        c = el.scrollHeight
      const resized = width !== w || height !== h || content !== c
      if (!resized && top === el.scrollTop) return
      // Measuring the composer can temporarily shrink the scroll range
      // before ResizeObserver fires. The browser clamps scrollTop at that
      // intermediate size, so preserve the last anchor across the whole resize.
      const clamped = Math.abs(el.scrollTop - Math.min(top, c - h)) <= 1
      if (resized && (height !== h || clamped)) {
        if (pinned.current) el.scrollTop = c - h
        else if (row) {
          if (!row.isConnected)
            row =
              column.querySelector<HTMLElement>(
                '[data-scroll-row="' + CSS.escape(row.dataset.scrollRow!) + '"]',
              ) || undefined
          if (row) {
            const rect = row.getBoundingClientRect()
            el.scrollTop +=
              rect.top +
              (w !== width ? Math.min(offset, rect.height) : offset) -
              el.getBoundingClientRect().bottom
          }
        }
      } else if (resized && w === width && row && !pinned.current) {
        // The reader scrolled in the same frame as rows were added above: keep
        // their own movement and take back only what the new rows shifted.
        if (!row.isConnected)
          row =
            column.querySelector<HTMLElement>(
              '[data-scroll-row="' + CSS.escape(row.dataset.scrollRow!) + '"]',
            ) || undefined
        if (row)
          el.scrollTop +=
            row.getBoundingClientRect().top + offset - el.getBoundingClientRect().bottom + (el.scrollTop - top)
      }
      width = w
      height = h
      content = c
      remember()
    }
    el.scrollTop = content - height
    remember()
    settle.current = sync
    const observer = new ResizeObserver(sync)
    observer.observe(el)
    observer.observe(column)
    el.addEventListener('scroll', sync)
    return () => {
      observer.disconnect()
      el.removeEventListener('scroll', sync)
    }
  }, [])
  // Earlier messages load while the reader scrolls: hold the place in the same
  // step that adds them. The observer alone can be a frame late, a visible jump.
  useLayoutEffect(() => settle.current?.(), [start])
  useLayoutEffect(() => {
    if (!pinned.current && end !== last.current) latest.current!.hidden = false
    last.current = end
  }, [end])
  return { box, latest }
}
