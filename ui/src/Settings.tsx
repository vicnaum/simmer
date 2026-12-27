import { useStore } from './store'
import { overlay } from './optimistic'
import { post, perform, notice, report, type ResponseInfo } from './actions'
import { drain } from './delivery'
import type { Session } from './types'
export const claudeModels = [
  ['claude-opus-5-6', 'Opus 5.6'],
  ['claude-opus-5-5', 'Opus 5.5'],
  ['claude-fable-5-2', 'Fable'],
  ['claude-sonnet-5-6', 'Sonnet 5.6'],
  ['claude-sonnet-5-5', 'Sonnet 5.5'],
  ['claude-haiku-5-5', 'Haiku'],
]
/** "claude-opus-4-8" -> "Opus 4.8" */
export const modelLabel = (id: string) => {
  const [, name, version] = id.match(/^claude-([a-z]+)-(\d+(?:-\d)?)(?!\d)/) || []
  return name ? name[0].toUpperCase() + name.slice(1) + ' ' + version.replace('-', '.') : id
}
const efforts: Record<string, string> = {
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra high',
  max: 'Max',
  ultra: 'Ultra',
}
export function configure(s: Session, setting: 'model' | 'effort' | 'daybreak', value: string | boolean) {
  const sid = s.sid,
    key = 'config:' + sid
  return perform(sid, key, async () => {
    const state = useStore.getState()
    if (s.cli !== 'codex') {
      notice(sid, 'Running /' + setting + '…')
      const r = await post<
        ResponseInfo & { restore_error?: string; session_only?: boolean; delivered?: boolean }
      >('command', { sid, cmd: setting, arg: value })
      if ((r as { pending?: boolean }).pending) {
        notice(sid, 'Switches the ' + setting + ' to ' + value + ' when Claude is back at the prompt.')
        return
      }
      report(sid, r)
      if (!useStore.getState().picker[sid])
        notice(
          sid,
          r.restore_error ||
            (r.delivered
              ? 'Ran /' + setting + ' ' + value + (r.session_only ? ' for this session' : '') + '.'
              : '/' + setting + ' was not confirmed.'),
        )
      return
    }
    const session: Partial<Session> = {}
    if (setting === 'model') {
      const model = state.data?.codex_models.find((m) => m.id === value)
      if (!model) return
      session.pending_model = model.id
      session.pending_effort = model.supportedReasoningEfforts.includes(s.pending_effort || '')
        ? s.pending_effort
        : model.defaultReasoningEffort
      session.daybreak_availability = model.daybreakAvailability
      session.daybreak_enabled = !!s.daybreak_enabled && model.daybreakAvailability === 'available'
    } else if (setting === 'effort') session.pending_effort = String(value)
    else session.daybreak_enabled = !!value
    const r = await overlay(key, [{ key: s.key, session }], async () => {
      const result = await post<Partial<Session> & { notice?: string }>('codex-config', {
        sid,
        [setting]: value,
      })
      for (const field of Object.keys(session))
        if (Object.hasOwn(result, field)) Object.assign(session, { [field]: result[field as keyof Session] })
      return result
    })
    notice(
      sid,
      r.notice ||
        (setting === 'daybreak'
          ? 'Daybreak ' + (value ? 'enabled.' : 'disabled.')
          : 'Saved - applies to your next message.'),
    )
  }).finally(() => drain(s))
}
export function Settings({ s }: { s: Session }) {
  const models = useStore((st) => st.data?.codex_models)
  const busy = useStore((st) => st.busy['config:' + s.sid])
  // Codex settings follow its own rules. Claude's /model and /effort always work: while Claude is busy, sess applies
  // them as soon as it is back at the prompt.
  const disabled = useStore((st) => s.cli === 'codex' && !!st.local[s.sid]?.some((i) => i.locked))
  const codex = s.cli === 'codex'
  const ready = s.status === 'idle' || s.status === 'shell'
  if (codex ? !models?.length : !s.running || s.kind !== 'bg')
    return s.model_name ? (
      <span className="dock-fact">
        {s.model_name}
        {s.effort && (
          <>
            {' '}
            <span className="hint">{s.effort}</span>
          </>
        )}
      </span>
    ) : null
  const model =
    models?.find((m) => m.id === (s.pending_model || s.model_name)) || models?.find((m) => m.isDefault)
  const menu = (key: 'model' | 'effort', options: string[][], current: string) => {
    const label = key === 'model' ? 'Model' : 'Effort'
    const list = options.map(([value, name]) => (
      <option key={value} value={value}>
        {name}
      </option>
    ))
    return (
      <span className="dock-fact">
        <select
          data-tip={
            !codex && !ready
              ? 'Change the ' + key + ' for this session: it switches when Claude is back at the prompt'
              : 'Change the ' + key + ' for this session'
          }
          aria-label={codex ? 'Codex ' + key : label}
          data-cmd={codex ? undefined : key}
          data-codex-setting={codex ? key : undefined}
          value={codex ? current : ''}
          disabled={busy || !options.length || disabled}
          onChange={(e) => configure(s, key, e.target.value)}
        >
          {codex ? (
            list
          ) : (
            <>
              <option value="" disabled>
                {current || label}
              </option>
              <optgroup label={'Set ' + key + ' for this session'}>{list}</optgroup>
            </>
          )}
        </select>
      </span>
    )
  }
  return (
    <>
      {menu(
        'model',
        codex ? models?.map((m) => [m.id, m.displayName]) || [] : claudeModels,
        s.pending_model || s.model_name,
      )}
      {menu(
        'effort',
        codex
          ? model?.supportedReasoningEfforts.map((e) => [e, efforts[e] || e]) || []
          : Object.entries(efforts).slice(0, 5),
        s.pending_effort || s.effort,
      )}
      {codex && (s.pending_model || s.pending_effort) && (
        <span className="dock-fact hint">applies to your next message</span>
      )}
      {busy && <span role="status" className="control-spinner" aria-label="Saving…" />}
    </>
  )
}
