import { useState } from 'react'
import { failure, post } from './actions'
import { load, save, useStore } from './store'

/** Write to one subagent, under its conversation. The draft survives a reload like the main one. */
export function TellAgent({ sid, agent }: { sid: string; agent: string }) {
  const saved = 'sess.agent-draft.' + agent
  const [text, setText] = useState(() => load(saved, ''))
  const [sent, setSent] = useState<string[]>([])
  const [error, setError] = useState('')
  const [sending, setSending] = useState(false)
  const finished = useStore((st) => !!st.conversations[sid]?.activity?.agents?.find((a) => a.id === agent)?.finished)
  const read = useStore((st) =>
    (st.conversations[sid + '/' + agent]?.rows || []).flatMap((r) => (r.k === 'prompt' ? [r.text.trim()] : [])).join('\0'),
  ).split('\0')
  const waiting = sent.filter((t) => !read.includes(t))
  const write = (value: string) => {
    setText(value)
    if (value) save(saved, value)
    else localStorage.removeItem(saved)
  }
  const send = async () => {
    const value = text.trim()
    if (!value || sending) return
    write('')
    setError('')
    setSending(true)
    setSent((old) => [...old, value])
    try {
      await post('tell-agent', { sid, id: agent, text: value })
    } catch (e) {
      setSent((old) => old.filter((t) => t !== value))
      write(value)
      setError(failure(e))
    } finally {
      setSending(false)
    }
  }
  return (
    <div className="dock">
      <div className="dock-in tell-agent">
        {waiting.map((t, i) => (
          <div className="tell-waiting" key={i}>
            <span className="activity-spinner" aria-hidden="true" /> {t}
          </div>
        ))}
        {error && <div className="control-error" role="alert">{error}</div>}
        <div className="tell-row">
          <textarea
            autoFocus
            rows={Math.min(8, text.split('\n').length)}
            aria-label="Message to this subagent"
            placeholder={
              finished
                ? 'This subagent has finished. Your message wakes it up again (Enter to send)'
                : 'Write to this subagent. It reads your message at its next step (Enter to send)'
            }
            value={text}
            onChange={(e) => write(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault()
                void send()
              }
            }}
          />
          <button className="primary" disabled={!text.trim() || sending} data-tip="Send to this subagent (Enter)" onClick={send}>
            Send
          </button>
        </div>
      </div>
    </div>
  )
}
