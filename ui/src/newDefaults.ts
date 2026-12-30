import { accountsOf } from './format'
import type { Snapshot } from './types'

/** What a new session can start on: every Claude account, then Codex. */
export const agentsOf = (usage?: Snapshot['usage'] | null) => [...(accountsOf(usage).length ? accountsOf(usage) : ['a']), 'codex']
/** The chosen default, or the first Claude account when that one is gone. */
export function defaultAgent(data?: Pick<Snapshot, 'usage' | 'new_session_agent'> | null) {
  const chosen = data?.new_session_agent || 'a'
  return agentsOf(data?.usage).includes(chosen) ? chosen : 'a'
}
export const agentName = (id: string, several = true) =>
  id === 'codex' ? 'Codex' : several ? 'Claude ' + id.toUpperCase() : 'Claude'
