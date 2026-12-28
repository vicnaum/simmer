import { useState } from 'react'
import { subPrices } from './format'
import { useStore } from './store'
import { change, drain, update, promptText, type Item } from './delivery'
import { release, type Attachment } from './drafts'
import { perform } from './actions'
import { renderPromptText } from './text'
import type { Session } from './types'

export function FileChip({ a }: { a: Attachment }) {
  if (a.kind === 'image' && (a.path || a.preview))
    return (
      <span>
        <img
          src={a.path ? '/api/upload?path=' + encodeURIComponent(a.path) : a.preview}
          alt={a.name}
          data-act="zoom"
        />
        {a.error && <span className="small">{a.error}</span>}
      </span>
    )
  if (a.path)
    return (
      <a href="#" className="attachment-file fpath" data-path={a.path}>
        {a.name}
      </a>
    )
  return (
    <span className="attachment-file">
      {a.name} {a.upload ? ' · uploading…' : a.error}
    </span>
  )
}
const labels = {
  waiting: 'Queued',
  sending: 'Sending…',
  queued: 'Queued',
  editing: 'Out of the queue while you edit it',
  handed: 'In Claude’s queue · editing is closed',
  confirm: 'Awaiting confirmation',
  unconfirmed: 'Checking…',
  failed: 'Failed',
  delivered: '',
  cancelled: '',
}
export function Bubble({ s, item }: { s: Session; item: Item }) {
  const { id, state } = item
  const [editing, edit] = useState<string>(),
    [copy, copied] = useState(false)
  const key = 'outbox:' + s.sid + ':' + id
  const busy = useStore((st) => st.busy[key])
  const run = (action: string) =>
    perform(s.sid, key, async () => {
      if (
        action === 'edit' ||
        action === 'cancel' ||
        action === 'now' ||
        action === 'retry' ||
        action === 'replace'
      ) {
        await change(s, item, action, editing)
        edit(undefined)
      } else if (action === 'start' || action === 'noedit') {
        const start = action === 'start'
        edit(start ? item.text : undefined)
        if (!item.source) {
          update(s.sid, id, { editing: start })
          if (!start) void drain(s)
          return
        }
        // Simmer sends it as soon as the turn ends, so it has to be out of the queue there while it is edited.
        try {
          await change(s, item, start ? 'hold' : 'release')
        } catch (e) {
          edit(undefined)
          throw e
        }
      } else {
        await navigator.clipboard.writeText(promptText(item))
        copied(true)
        setTimeout(() => copied(false), 1500)
      }
    })
  const tips = {
    edit: 'Save the edit to this queued message',
    noedit: 'Put the original message back into the queue',
    retry: 'Try sending this message again',
    replace: 'Set aside the existing input and retry sending this message',
    now: 'Send this message ahead of the other queued messages',
    start: 'Change this message before it is delivered',
    copy: 'Copy the failed message to the clipboard',
    cancel: 'Remove this message from the delivery queue',
  }
  const btn = (action: keyof typeof tips, label: string) => (
    <button
      data-act={'ob-' + action}
      data-tip={tips[action]}
      disabled={busy || (action === 'edit' && !editing?.trim() && !item.attachments.length)}
      onClick={() => run(action)}
    >
      {label}
    </button>
  )
  const editable =
    ['failed', 'queued', 'editing'].includes(state) ||
    (!item.locked && !item.source && ['waiting', 'confirm'].includes(state))
  return (
    <div
      className={'msg prompt outgoing ' + state}
      data-message={id}
      data-owner={s.sid}
      data-scroll-row={'outgoing:' + id}
      aria-busy={busy}
    >
      <div className="bubble">
        {editing !== undefined ? (
          <textarea
            id="obx-edit"
            aria-label="Edit pending message"
            rows={2}
            autoFocus
            value={editing}
            onChange={(e) => edit(e.target.value)}
          />
        ) : (
          <span
            style={{ display: 'contents' }}
            dangerouslySetInnerHTML={{ __html: renderPromptText(item.text, s.asks) }}
          />
        )}
        {item.attachments.map((a, i) => (
          <span key={i}>
            <FileChip a={a} />
            {editing !== undefined && !item.source && !a.path && (
              <button
                data-tip={'Remove ' + a.name + ' from the queued message'}
                onClick={() => {
                  release(a)
                  update(s.sid, id, { attachments: item.attachments.filter((b) => b !== a) })
                }}
              >
                Remove {a.name}
              </button>
            )}
          </span>
        ))}
      </div>
      <div className="label">
        <span className="delivery-status" role="status">
          {(busy || ['waiting', 'sending', 'queued', 'handed', 'unconfirmed'].includes(state)) && (
            <span className="send-spinner" />
          )}{' '}
          {item.phase
            ? item.phase[0].toUpperCase() + item.phase.slice(1) + '…'
            : state === 'handed' && s.cli === 'codex'
              ? 'Handed to Codex · editing is closed'
              : labels[state]}
          {item.error && state !== 'confirm' ? ' · ' + subPrices(item.error, s.account) : ''}
        </span>
        {editing !== undefined ? (
          <>
            {btn('edit', 'Save')}
            {btn('noedit', 'Cancel edit')}
          </>
        ) : (
          editable && (
            <>
              {state === 'failed' && (
                <>
                  {btn('retry', 'Retry')}
                  {item.source &&
                    item.error?.startsWith("Claude's input box has text") &&
                    btn('replace', 'Replace and send')}
                </>
              )}
              {state === 'queued' && btn('now', 'Send now')}
              {btn('start', state === 'editing' ? 'Go on editing' : 'Edit')}
              {state === 'editing' && btn('noedit', 'Send as it was')}
              {state === 'failed' && btn('copy', copy ? 'Copied' : 'Copy')}
              {btn('cancel', 'Cancel')}
            </>
          )
        )}
      </div>
    </div>
  )
}
