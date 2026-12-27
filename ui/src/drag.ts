import { useStore } from './store'
import { starInProject, askArchive, panel, adopt, detach } from './controls'
import type { Session } from './types'
let drag: { key: string; project?: HTMLElement; row: HTMLElement; kid: boolean; path: string; zone?: string } | undefined
export function startDrag(e: React.DragEvent<HTMLDivElement>, s: Session, kid: boolean) {
  const row = e.currentTarget
  const project = row.closest<HTMLElement>('.proj') ?? undefined
  drag = {
    key: s.key,
    row,
    project,
    kid,
    path: s.cwd,
    zone: row.closest<HTMLElement>('.zone')?.dataset.zone,
  }
  project?.classList.add('session-drag-source')
  row.classList.add('dragging')
  e.dataTransfer.effectAllowed = 'move'
  e.dataTransfer.setData('text/plain', s.key)
}
function clear() {
  document
    .querySelectorAll('.drop,.project-drop,.nest-drop')
    .forEach((el) => el.classList.remove('drop', 'project-drop', 'nest-drop'))
}
export function endDrag() {
  drag?.project?.classList.remove('session-drag-source')
  drag?.row.classList.remove('dragging')
  drag = undefined
  clear()
}
function dragTarget(e: React.DragEvent, drop = false) {
  if (!drag) return
  const s = useStore.getState().data?.sessions[drag.key]
  if (!s) return endDrag()
  const el = e.target as HTMLElement
  const header = el.closest<HTMLElement>('.ph'),
    cwd = header?.parentElement?.dataset.p
  const zone = el.closest<HTMLElement>('.zone')
  // The middle of another session's row: make the dragged session its worker. The row's top and bottom
  // edges keep the area's own drop (star, archive), so those still work between rows.
  const row = el.closest<HTMLElement>('.item[data-branch]')
  const box = row?.getBoundingClientRect()
  const lead = row && row.dataset.branch !== s.key ? useStore.getState().data?.sessions[row.dataset.branch!] : undefined
  const middle = !!box && e.clientY > box.top + box.height * 0.2 && e.clientY < box.bottom - box.height * 0.2
  clear()
  if (lead && middle && !(s.parent_chosen && s.parent === lead.key)) {
    if (drop) void adopt(s, lead)
    else row!.classList.add('nest-drop')
  } else if (header && drag.kid && (header.parentElement === drag.project || cwd === s.cwd)) {
    if (drop) void detach(s)
    else header.classList.add('project-drop')
  } else if (header && cwd && s.cli === 'claude' && cwd !== s.cwd) {
    if (drop) panel({ kind: 'move-project', key: s.key, target: cwd, detach: drag.kid })
    else header.classList.add('project-drop')
  } else if (zone && zone.dataset.p === drag.path) {
    const target = zone.dataset.zone
    const star = !(s.agent_only && s.role === 'worker') && (target === 'recent' || (target === 'keep' && drag.zone !== 'keep')) &&
      (!s.kept || s.state === 'done')
    const archive = target === 'archived' && s.state !== 'done'
    if (!star && !archive) return
    if (!drop) zone.classList.add('drop')
    else if (star) void starInProject(s)
    else void askArchive(s)
  } else return
  e.preventDefault()
  e.dataTransfer.dropEffect = 'move'
  if (drop) endDrag()
}
export const dragHandlers = {
  onDragEnter: (e: React.DragEvent) => dragTarget(e),
  onDragOver: (e: React.DragEvent) => dragTarget(e),
  onDragLeave: (e: React.DragEvent) => {
    if (!e.currentTarget.contains(e.relatedTarget as Node)) clear()
  },
  onDrop: (e: React.DragEvent) => dragTarget(e, true),
  onDragEnd: endDrag,
}
