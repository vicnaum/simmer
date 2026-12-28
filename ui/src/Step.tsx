import { useEffect } from 'react'
import { adopt } from './actions'
import { useClock } from './common'
import { mmss } from './format'
import { useStore } from './store'
import type { Session } from './types'

export type Step = { id: string; action: string; slim?: boolean; since: number; phase?: string; lost?: boolean }

const names: Record<string, string> = {
  slim: 'Slimming this session',
  resume: 'Waking this session',
  restart: 'Restarting this session',
  'continue-account': 'Moving this session to the other account',
  fork: 'Making the fork',
  rewind: 'Going back in the conversation',
  'move-project': 'Moving this session',
  move: 'Moving this session to the background',
  stop: 'Closing this session',
  archive: 'Archiving this session',
}
export const stepName = (step: Step) =>
  step.action === 'resume' && step.slim ? names.slim : names[step.action] || 'Working on this session'

/** One place that says what happens right now, also when this window was opened or reloaded in the middle of it. */
export function StepCard({ s }: { s: Session }) {
  const step = useStore((st) => st.steps[s.sid])
  useEffect(() => adopt(s), [s.sid])
  return step ? <Card step={step} /> : null
}
function Card({ step }: { step: Step }) {
  const seconds = Math.max(0, useClock() - step.since)
  return (
    <div className="card step" role="status" aria-live="polite">
      <h3>
        <span className="activity-spinner" aria-hidden="true" /> {stepName(step)}… <span className="step-time">{mmss(seconds)}</span>
      </h3>
      <div>{step.lost ? 'Simmer does not answer right now. This window keeps asking.' : step.phase ? step.phase + '.' : ''}</div>
      <div className="hint">
        {seconds < 60
          ? 'Nothing to do for you: it goes on by itself.'
          : 'This takes longer than usual, probably because your Mac is busy. It goes on by itself, also when you open another session. Please don’t start it again.'}
      </div>
    </div>
  )
}
