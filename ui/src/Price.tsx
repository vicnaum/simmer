import { useState } from 'react'
import { apiCostLabel, apiCostLine, apiCostTip, apiNote, branchCostTip } from './format'
import { get } from './stream'
import { useStore } from './store'
import type { BranchCost, Session } from './types'

type Detail = { key: string; sid: string; version: string; api_cost: BranchCost }
const cache = new Map<string, Detail>()
const pending = new Map<string, Promise<Detail>>()
export function Price({ s, mode = 'row' }: { s: Session; mode?: 'row' | 'branch' | 'current' }) {
  const [detail, setDetail] = useState<Detail>()
  const cost = s.api_cost
  if (!cost) return mode === 'row' ? <span className="row-api-cost" /> : null
  const { key, sid } = s,
    { version } = cost
  const matches = (d?: Detail) => d?.key === key && d.sid === sid && d.version === version
  const value = matches(detail) ? detail : cache.get(key)
  const full = matches(value) ? value?.api_cost : undefined
  const current = mode === 'current'
  const shown = current ? cost.current : cost
  const label = apiCostLine(current ? 'This session' : 'Branch total', shown, s.account)
  const title = !full
    ? label + (shown?.usd == null ? '' : '\n' + apiNote(shown.usd, shown.usd_by_provider ?? s.account))
    : current
      ? apiCostTip(
          'This session since its last strip or fork',
          full.members.find((m) => m.sid === sid)?.cost ?? null,
        )
      : branchCostTip(full, sid)
  async function hover() {
    if (full) return
    const id = JSON.stringify([key, sid, version])
    const days = useStore.getState().data!.days
    const request =
      pending.get(id) ?? get<Detail>('/api/branch-cost?' + new URLSearchParams({ key, days: String(days) }))
    pending.set(id, request)
    try {
      const result = await request,
        row = useStore.getState().data?.sessions[key]
      if (matches(result) && row?.sid === sid && row.api_cost?.version === version) {
        cache.set(key, result)
        setDetail(result)
      }
    } catch {
      /* Keep the inline total and try again on the next hover. */
    } finally {
      pending.delete(id)
    }
  }
  return (
    <span className={mode === 'row' ? 'row-api-cost' : 'dock-api-' + mode} data-tip={title} onPointerEnter={hover}>
      {mode === 'row' ? apiCostLabel(cost, true, s.account) : label}
    </span>
  )
}
