import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, expect, test, vi } from 'vitest'
import { AccountCard, loginCommand, watchLogin, type Account } from './Accounts'
import { accountsOf, providerName, providerOf, sessionTotal, setPlanValues, usd } from './format'
import { useStore } from './store'

const base: Account = { account: 'c', home: '/Users/sam/.claude-c', logged_in: true, expired: false, email: 'sam@example.invalid',
  plan: { name: 'Max', price: 100 }, price: null, same_as: null, problem: null, shared: true, own_settings: false, stamp: 'x' }
const show = (card: Partial<Account>) => renderToStaticMarkup(<AccountCard card={{ ...base, ...card }} busy={false} act={() => {}} />)
beforeEach(() => useStore.setState({ data: undefined }))

test('an account card shows the login and offers only what fits', () => {
  const ready = show({})
  expect(ready).toContain('Claude C')
  expect(ready).toContain('sam@example.invalid · ready')
  expect(ready).toContain('Max, $100 a month (as Claude reports it)')
  expect(ready).not.toContain('Log in')
  const out = show({ logged_in: false, email: null, plan: null, problem: 'Not logged in. Sign in to Claude C.' })
  expect(out).toContain('not logged in')
  expect(out).toContain('>Log in<')
  expect(out).not.toContain('<select')
  expect(show({ expired: true })).toContain('>Log in again<')
  const twice = show({ same_as: 'b', problem: 'Claude C has the same login as Claude B.' })
  expect(twice).toContain('same login as Claude B')
  expect(twice).toContain('>Log in again<')
  expect(show({ price: 60 })).toContain('$60 a month')
})

test('the usual account can not be removed and has no folder line', () => {
  const html = show({ account: 'a', shared: undefined, own_settings: undefined })
  expect(html).toContain('<b>Claude</b>')
  expect(html).not.toContain('Remove')
  expect(html).not.toContain('.claude-c')
})

test('the fallback command names the folder of a further account only', () => {
  expect(loginCommand({ account: 'a', home: '/Users/sam/.claude' })).toBe('claude auth login')
  expect(loginCommand({ account: 'c', home: '/Users/sam/my work' })).toBe("CLAUDE_CONFIG_DIR='/Users/sam/my work' claude auth login")
})

test('waiting for a login ends with the login, after ten minutes or when cancelled', async () => {
  vi.useFakeTimers()
  try {
    let card = { ...base, logged_in: true, stamp: 'old' }
    const ask = vi.fn(async () => card), done = vi.fn(), late = vi.fn()
    watchLogin('old', ask, done, late)
    await vi.advanceTimersByTimeAsync(9 * 60_000)
    expect([done.mock.calls.length, late.mock.calls.length]).toEqual([0, 0])
    await vi.advanceTimersByTimeAsync(2 * 60_000)
    expect(late).toHaveBeenCalledTimes(1)
    const asked = ask.mock.calls.length
    await vi.advanceTimersByTimeAsync(60 * 60_000)
    expect(ask).toHaveBeenCalledTimes(asked)

    watchLogin('old', ask, done, late)
    card = { ...card, stamp: 'new' }
    await vi.advanceTimersByTimeAsync(3000)
    expect(done).toHaveBeenCalledWith(card)
    watchLogin('old', ask, done, late)()
    await vi.advanceTimersByTimeAsync(20 * 60_000)
    expect([done.mock.calls.length, late.mock.calls.length]).toEqual([1, 1])
  } finally {
    vi.useRealTimers()
  }
})

test('any number of accounts have their names, meters and prices', () => {
  expect(accountsOf({ claude: 1, codex: 1, 'claude-c': 1, 'claude-b': null })).toEqual(['a', 'b', 'c'])
  expect(['a', 'b', 'd'].map((a) => providerName(providerOf(a)))).toEqual(['Claude', 'Claude B', 'Claude D'])
  setPlanValues({ a: { ratio: 10, week: 46 }, c: { ratio: 5, week: 23 } })
  expect(usd(50, 'c')).toBe('$10.00')
  expect(usd(30, { claude: 10, 'claude-c': 10, 'claude-b': 10 })).toBe('$13.00') // B isn't measured yet: API price
  expect(sessionTotal([{ account: 'c', api_cost: { usd: 50, current: null, version: '' } }])).toContain('$10.00')
  setPlanValues(null)
})
