import { useStore, load, save } from './store'
import type { Session } from './types'
import { post, notice, delay, Rejection } from './actions'
export type Attachment = {
  name: string
  kind: 'image' | 'file'
  path?: string
  file?: Blob
  preview?: string
  upload?: Promise<void>
  error?: string
}
type Draft = {
  text: string
  attachments: Attachment[]
  cursor?: [number, number, 'forward' | 'backward' | 'none']
  height?: number
  scrollTop?: number
}
const drafts = new Map<string, Draft>()
export const uid = () => crypto.randomUUID().replaceAll('-', '')
export function draft(s: Session) {
  const current = drafts.get(s.key)
  if (current) return current
  let saved = load<Partial<Draft> | null>('sess.branch-draft.' + s.key, null)
  // Older account switches saved drafts under a separate branch for the copy.
  // Never overwrite the original draft (including a deliberate clear).
  if (!saved && s.account_history?.length) {
    for (const sid of [s.sid, ...(s.draft_sources || [])]) {
      const copy = load<Partial<Draft> | null>('sess.branch-draft.' + sid, null)
      if (copy?.text || copy?.attachments?.length) {
        saved = copy
        break
      }
    }
  }
  for (const sid of [s.sid, ...(s.draft_sources || []), s.key]) saved ??= load('sess.draft.' + sid, null)
  const value: Draft = { text: '', attachments: [], ...saved }
  drafts.set(s.key, value)
  return value
}
const leases = new Map<string, { signature: string; request: Promise<void> }>()
export function lease(owner: string, sid: string, files: Attachment[], force = false) {
  const images = [...new Set(files.filter((f) => f.kind === 'image' && f.path).map((f) => f.path!))]
  const signature = JSON.stringify(images),
    prev = leases.get(owner)
  if (!force && ((!prev && !images.length) || signature === prev?.signature)) return
  const id = load('sess.draft-owner', '') || uid()
  save('sess.draft-owner', id)
  const request: Promise<void> = (prev?.request || Promise.resolve()).then(async () => {
    for (let i = 0; leases.get(owner)?.request === request; i++) {
      try {
        const r = await post<{ missing: string[] }>('draft-uploads', {
          owner: id + ':' + owner.toLowerCase(),
          images,
        })
        if (r.missing.length && leases.get(owner)?.request === request)
          notice(sid, 'An attachment is unavailable. Remove it and attach a fresh copy.')
        return
      } catch (e) {
        if (i >= 2) {
          if (leases.get(owner)?.request === request) {
            leases.delete(owner)
            notice(sid, 'Could not renew the saved attachments.')
          }
          return
        }
        await delay(500 * 2 ** i)
      }
    }
  })
  leases.set(owner, { signature, request })
}
export function persist(s: Session) {
  const d = draft(s)
  const attachments = d.attachments
    .filter((a) => a.path)
    .map(({ name, kind, path }) => ({ name, kind, path }))
  try {
    localStorage.setItem(
      'sess.branch-draft.' + s.key,
      JSON.stringify(d.text || attachments.length ? { ...d, attachments } : {}),
    )
  } catch {
    notice(s.sid, 'The browser could not save this draft.')
  }
  lease('draft:' + s.key, s.sid, attachments)
}
export function refresh(s: Session) {
  persist(s)
  useStore.setState((state) => ({
    draftRevision: { ...state.draftRevision, [s.key]: (state.draftRevision[s.key] || 0) + 1 },
  }))
}
export function restore(s: Session, text: string, attachments: Attachment[] = []) {
  const d = draft(s)
  d.text = [d.text.trimEnd(), text].filter(Boolean).join('\n\n')
  d.attachments.push(...attachments)
  d.cursor = [d.text.length, d.text.length, 'none']
  refresh(s)
}
export function release(a: Attachment) {
  if (a.preview) URL.revokeObjectURL(a.preview)
  delete a.preview
}
export async function upload(file: Blob, name: string, kind: Attachment['kind']) {
  const data = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).split(',')[1])
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(file)
  })
  return (
    await post<{ path: string }>(kind === 'image' ? 'upload' : 'file', {
      data,
      ...(kind === 'image' ? { media: file.type } : { name }),
    })
  ).path
}
export function startUpload(s: Session, a: Attachment) {
  a.error = ''
  a.upload = (async () => {
    for (let i = 0; ; i++) {
      try {
        a.path = await upload(a.file!, a.name, a.kind)
        release(a)
        delete a.file
        break
      } catch (e) {
        if (i === 2 || (e instanceof Rejection && e.status < 500)) {
          a.error = e instanceof Error ? e.message : String(e)
          break
        }
        await delay(500 * 2 ** i)
      }
    }
    delete a.upload
    refresh(s)
  })()
}
export function addFiles(s: Session, files: File[]) {
  for (const file of files) {
    const kind = file.type.startsWith('image/') ? 'image' : 'file'
    const a: Attachment = {
      file,
      name: file.name || 'Image attachment',
      kind,
      preview: kind === 'image' ? URL.createObjectURL(file) : undefined,
    }
    draft(s).attachments.push(a)
    startUpload(s, a)
  }
  refresh(s)
}
