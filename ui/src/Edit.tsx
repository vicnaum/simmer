import { useState } from 'react'
import { resolve, save, useStore } from './store'
import { post, perform, follow, notice, report, delay, type ResponseInfo } from './actions'
import { upload, restore, type Attachment } from './drafts'
import { enqueue, inTransit, local } from './delivery'
import type { Session } from './types'
export type Rewind = { pos: number; uuid?: string; text: string; images: number[] }
function setRewind(sid: string, value?: Rewind) {
  useStore.setState((s) => ({ rewind: { ...s.rewind, [sid]: value } }))
}
export function cut(sid: string, pos?: number) {
  const cuts = { ...useStore.getState().cuts }
  if (pos == null) delete cuts[sid]
  else cuts[sid] = { pos }
  save('sess.stop-edits', cuts)
  useStore.setState({ cuts })
}
export function interrupt(s: Session, dismiss = false) {
  return perform(s.sid, 'esc:' + s.sid, async () => {
    const esc = () =>
      post<{ restored?: string; stopped?: boolean; sent?: string }>('key', { sid: s.sid, key: 'esc', dismiss })
    const busy = () => {
      const { data } = useStore.getState()
      return !!data && resolve(data, s.sid)?.status === 'busy'
    }
    // Esc right after sending: wait for the message to land, then stop the turn it started.
    const early = !dismiss && !busy() && inTransit(s.sid)
    if (early) {
      notice(s.sid, 'Stopping…')
      while (!busy() && local(s.sid).some((i) => i.locked)) await delay(100)
      if (!busy() && !inTransit(s.sid)) {
        notice(s.sid, '')
        return // the message wasn't sent after all
      }
    }
    let r = await esc()
    while (early && !r.sent && inTransit(s.sid)) {
      await delay(300)
      r = await esc()
    }
    if (dismiss) useStore.setState((st) => ({ picker: { ...st.picker, [s.sid]: false } }))
    if (r.restored) restore(s, r.restored)
    notice(
      s.sid,
      dismiss
        ? 'Esc sent.'
        : r.restored
          ? 'Stopped early: your message is back in the box.'
          : r.sent
            ? 'Turn stopped.'
            : s.cli === 'claude' && !r.stopped
              ? "Didn't stop yet: retry or open in terminal."
              : 'Turn already stopped.',
    )
  })
}
export function Edit({
  s,
  pos,
  latest,
  blocked,
}: {
  s: Session
  pos: number
  latest: boolean
  blocked: boolean
}) {
  const { sid } = s
  const [failed, setFailed] = useState(false)
  const [asking, ask] = useState(false)
  const key = 'edit:' + sid
  const busy = useStore((st) => st.busy[key])
  if (blocked || s.cli !== 'claude') return null
  const ready = !s.running || (s.kind === 'bg' && ['busy', 'idle', 'shell'].includes(s.status))
  const same = latest && ready
  // Going back further needs sess's mod. A closed session gets it when it wakes up.
  const back = !latest && ready && (!s.running || !!s.mod)
  const run = (inPlace: boolean) =>
    perform(sid, key, async () => {
      if (local(sid).some((i) => i.locked)) return
      if (inPlace) {
        try {
          const r = await post<
            ResponseInfo & { text: string; images?: Attachment[]; missing_images?: number }
          >('stop-edit', { sid, pos, wake: !s.running, earlier: !latest })
          restore(s, r.text || '', r.images || [])
          cut(sid, pos)
          report(sid, r)
          if (r.missing_images) notice(sid, r.missing_images + ' image attachments could not be recovered.')
        } catch (e) {
          setFailed(true)
          throw e
        } finally {
          ask(false)
        }
      } else {
        ask(false)
        const edit = { pos, text: '', images: [] }
        setRewind(sid, edit)
        const result = await post<Rewind>('rewind', { sid, pos })
        if (useStore.getState().rewind[sid] === edit) setRewind(sid, { ...result, pos })
      }
    })
  const branch = (
    <button data-tip="Edit this message and continue from here in a new branch" disabled={busy} onClick={() => run(false)}>
      {asking ? 'In a new branch' : 'Edit and resend from here'}
    </button>
  )
  if (back && !failed)
    return asking ? (
      <span className="edit-ask" role="group" aria-label="Edit this message">
        Everything after this message leaves the conversation.
        <button autoFocus disabled={busy} onClick={() => run(true)}>
          {busy ? 'Going back…' : 'Go back here'}
        </button>
        {(!s.running || s.status === 'idle') && branch}
        <button disabled={busy} onClick={() => ask(false)}>
          Cancel
        </button>
      </span>
    ) : (
      <button data-tip="Go back to this message and change it" disabled={busy} onClick={() => ask(true)}>
        Edit
      </button>
    )
  return (
    <>
      {same && (
        <button
          data-act="stop-edit"
          data-tip={s.status === 'busy'
            ? 'Interrupt the current turn and bring your message back into the draft'
            : 'Bring your last message back into the draft for editing'}
          className={s.status === 'busy' ? 'live' : ''}
          disabled={busy}
          onClick={() => run(true)}
        >
          {busy ? 'Editing…' : s.status === 'busy' ? 'Stop & edit' : 'Edit'}
        </button>
      )}
      {(!same || failed) && (!s.running || s.status === 'idle') && branch}
    </>
  )
}
export function RewindCard({ s, blocked }: { s: Session; blocked: boolean }) {
  const { sid } = s
  const edit = useStore((st) => st.rewind[sid])
  const busy = useStore((st) => st.busy['fork:' + sid])
  if (!edit) return null
  const submit = () =>
    perform(sid, 'fork:' + sid, async () => {
      const selected = useStore.getState().selected,
        files: Attachment[] = []
      for (const i of edit!.images) {
        const response = await fetch(
          '/api/image?' + new URLSearchParams({ sid, pos: String(edit!.pos), i: String(i) }),
        )
        if (!response.ok) throw Error('Could not load an image from the original message.')
        const name = 'Image attachment'
        files.push({ path: await upload(await response.blob(), name, 'image'), kind: 'image', name })
      }
      const { fork } = await post<{ fork: string }>('rewind', { sid, pos: edit!.pos, uuid: edit!.uuid })
      setRewind(sid)
      follow(s, fork, selected)
      enqueue({ ...s, sid: fork, key: fork, running: false }, edit!.text, files)
    })
  return (
    <div className="card rewind-card">
      <h3>Edit and resend from here</h3>
      {edit.uuid && (
        <textarea
          id="rewind-text"
          aria-label="Edit earlier message"
          autoFocus
          rows={4}
          disabled={busy}
          value={edit.text}
          onChange={(e) => setRewind(sid, { ...edit, text: e.target.value })}
        />
      )}
      {!!edit.images?.length && (
        <div className="hint">Resends {edit.images.length} attached images with the edited message.</div>
      )}
      <div className="row">
        <button
          className="primary"
          data-tip="Send the edited message in a new branch of this conversation"
          disabled={
            !edit.uuid ||
            busy ||
            blocked ||
            (s.running && s.status !== 'idle') ||
            (!edit.text.trim() && !edit.images.length)
          }
          onClick={submit}
        >
          {busy ? 'Creating fork…' : !edit.uuid ? 'Loading message…' : 'Resend in a fork'}
        </button>
        <button data-tip="Discard this edit and return to the conversation" disabled={busy} onClick={() => setRewind(sid)}>
          Cancel
        </button>
      </div>
    </div>
  )
}
