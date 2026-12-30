import { expect, test } from 'vitest'
import { agentName, agentsOf, defaultAgent } from './newDefaults'

const usage = { claude: null, 'claude-b': null, codex: null }
test('a new session offers every account and Codex', () => {
  expect(agentsOf(usage)).toEqual(['a', 'b', 'codex'])
  expect(agentsOf(null)).toEqual(['a', 'codex'])
})
test('the default is the chosen one while it exists', () => {
  expect(defaultAgent({ usage, new_session_agent: 'b' })).toBe('b')
  expect(defaultAgent({ usage, new_session_agent: 'codex' })).toBe('codex')
  expect(defaultAgent({ usage, new_session_agent: 'c' })).toBe('a')
  expect(defaultAgent(undefined)).toBe('a')
})
test('a single account needs no letter', () => {
  expect(agentName('a', false)).toBe('Claude')
  expect(agentName('b')).toBe('Claude B')
})
