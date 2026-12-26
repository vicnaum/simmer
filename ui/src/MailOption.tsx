import { useState } from 'react'
import { mailDefault, type Mode } from './recommend'

export function useMailOption(sid: string, option?: Mode) {
  const [picked, set] = useState<{ sid: string; checked: boolean }>()
  const checked = !!option?.count && !option.error && (picked?.sid === sid ? picked.checked : mailDefault(option))
  return {
    checked,
    mode: (name: string) => name === 'strip' && checked ? 'stripmail' : name,
    onChange: (value: boolean) => set({ sid, checked: value }),
  }
}

export function MailOption({ option, checked, onChange, disabled }: {
  option?: Mode; checked: boolean; onChange: (value: boolean) => void; disabled?: boolean
}) {
  if (!option?.count || option.error) return null
  return (
    <label className="mail-option">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span>Also remove agent mail<br />
        <span className="hint">{option.count} mails, {Math.round((option.mail || 0) * 100)}% of the session.
          The last 6 hours and the last 3 from each agent stay.</span>
      </span>
    </label>
  )
}
