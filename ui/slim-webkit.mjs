// Real clicks in WebKit (the engine of Simmer's window) on the Slim dialog, the 85% card, Smart distill setup and Settings.
// Run from ui with playwright-core and its WebKit installed: node slim-webkit.mjs. No Simmer backend. (npm install --no-save playwright-core)
// BROWSER=chromium runs the same checks in Chromium when WebKit isn't installed.
import assert from 'node:assert/strict'
import * as playwright from 'playwright-core'
import { createServer } from 'vite'

const server = await createServer({
  plugins: [
    {
      name: 'slim-test',
      resolveId: (id) => (id === '/fixture.js' ? process.cwd() + id : null),
      load: (id) =>
        id === process.cwd() + '/fixture.js'
          ? `
    import {createElement as h} from 'react'
    import {createRoot} from 'react-dom/client'
    import {useStore} from './src/store'
    import {Slim, SlimNudge} from './src/Slim'
    import {ForkForTask} from './src/Fork'
    import {DistillSetup} from './src/Distill'
    import {SlimSetting as SettingsPage} from './src/Setup'
    import './src/style.css'
    export {h, createRoot, useStore, Slim, SlimNudge, ForkForTask, DistillSetup, SettingsPage}
  `
          : null,
    },
  ],
  server: { host: '127.0.0.1', port: 0 },
})
await server.listen()
const browser = await playwright[process.env.BROWSER || 'webkit'].launch()
const SID = '11111111-1111-4111-8111-111111111111'
const session = (over = {}) => ({
  key: SID, sid: SID, cwd: '/p', title: 'Lead', cli: 'claude', kind: 'bg', state: 'active', running: true,
  status: 'idle', ctx: 900000, window: 1000000, warm_until: 0, last_prompt: 'fix the button', lineage: 'L',
  cost: { turn_cold: 7.2, turn_warm: 0.2, cache_read_per_million: 0.4 }, ...over,
})
const estimate = (strip, slims) => ({
  ctx: 900000, prompts: 40, keep: 10, slims,
  modes: {
    asis: { ctx: 900000, cost: 7.2 }, strip: { ctx: strip, cost: strip * 8e-6 },
    offload: { ctx: 300000, cost: 2.4 }, distill: { ctx: 303500, cost: 2.43, extra: 0.05 },
    smart: { ctx: 900000, cost: 7.2, extra: 0, results: 0 },
  },
})
const quote = {
  active: false, recommend: 'session', choices: { session: { reason: 'Discuss here', cost: 1.2 } },
  ctx: 900000, window: 1000000, space: 'ok', free: 100000, used_percent: 90,
}

async function open(render, est, view) {
  const page = await browser.newPage()
  const errors = []
  page.on('pageerror', (e) => errors.push(e))
  const calls = []
  await page.route('**/api/**', (route) => {
    const url = new URL(route.request().url())
    const name = url.pathname.slice(5)
    calls.push([name, route.request().method() === 'POST' ? route.request().postDataJSON() : url.search])
    if (name === 'slim-estimate') return route.fulfill({ json: est })
    if (name === 'distill' && url.searchParams.get('quote')) return route.fulfill({ json: quote })
    if (name === 'distill') return route.fulfill({ json: route.request().method() === 'POST' ? { ok: true } : { active: false } })
    if (name === 'continue-account') {
      const body = route.request().postDataJSON()
      if (!body.mode) return route.fulfill({ json: { ticket: 't' + (body.stop_work ? '-stop' : ''), modes: { asis: { ctx: 900000, cost: 7.2 } } } })
      return route.fulfill({ json: { sid: body.sid, account: body.target } })
    }
    return route.fulfill({ json: { ok: true } })
  })
  await page.route('**/next/', (route) =>
    route.fulfill({ contentType: 'text/html', body: '<div id="root" style="width:640px"></div>' }),
  )
  await page.goto(server.resolvedUrls.local[0])
  await page.evaluate(render, { s: session(), SID, view })
  return { page, calls, errors }
}

try {
  // 1. Slim dialog, R1: a repeat strip that frees 11% -> Smart distill preselected; Strip by a real click.
  {
    const { page, calls, errors } = await open(async ({ s }) => {
      const { h, createRoot, useStore, Slim } = await import('/next/fixture.js')
      useStore.setState({ data: { sessions: { [s.key]: s } }, slim: s.sid })
      createRoot(document.querySelector('#root')).render(h(Slim, { s, blocked: false, close: () => {} }))
    }, estimate(800000, 2))
    await page.locator('input[value="sdistill"]:checked').waitFor({ timeout: 5000 })
    assert.match(await page.locator('.slimwhy').innerText(), /Smart distill.*11%/s)
    assert.equal(await page.locator('input[value="offload"]').isVisible(), false)
    await page.getByText('More options…').click()
    assert.equal(await page.locator('input[value="offload"]').isVisible(), true)
    await page.locator('input[value="strip"]').click()
    assert.equal(await page.locator('input[value="strip"]').isChecked(), true)
    await page.getByRole('button', { name: 'Resume' }).click()
    await page.waitForTimeout(200)
    const slim = calls.find(([name]) => name === 'slim')
    assert.equal(slim?.[1].slim, 'strip')
    assert.equal(slim?.[1].keep, 10)
    assert.deepEqual(errors, [])
    await page.close()
  }
  // 2. Slim dialog -> Smart distill… opens the setup with the default instruction; Enter starts with the goal.
  {
    const { page, calls, errors } = await open(async ({ s }) => {
      const { h, createRoot, useStore, Slim, DistillSetup } = await import('/next/fixture.js')
      useStore.setState({ data: { sessions: { [s.key]: s } }, slim: s.sid })
      const View = () => {
        const setup = useStore((st) => st.setup)
        return setup ? h(DistillSetup, { s }) : h(Slim, { s, blocked: false, close: () => {} })
      }
      createRoot(document.querySelector('#root')).render(h(View))
    }, estimate(800000, 2))
    await page.locator('input[value="sdistill"]:checked').waitFor({ timeout: 5000 })
    await page.getByRole('button', { name: 'Smart distill…' }).click()
    const box = page.locator('#distill-goal')
    await box.waitFor({ timeout: 5000 })
    const value = await box.inputValue()
    assert.match(value, /^Keep every decision I made/)
    assert.match(value, /Next goal: $/)
    const at = await box.evaluate((el) => [document.activeElement === el, el.selectionStart, el.value.length])
    assert.deepEqual(at, [true, value.length, value.length])
    await page.keyboard.type('ship the launcher')
    await page.keyboard.press('Enter')
    await page.waitForTimeout(300)
    const start = calls.find(([name, body]) => name === 'distill' && body?.action === 'start')
    assert.ok(start, 'Enter started Smart distill')
    assert.match(start[1].goal, /Next goal: ship the launcher$/)
    assert.equal(start[1].mode, 'session')
    assert.deepEqual(errors, [])
    await page.close()
  }
  // 3. Cold-cache dialog, R3 + R5: a cold wake with a "tomorrow" message on a session slimmed twice.
  {
    const { page, calls, errors } = await open(async ({ s }) => {
      const { h, createRoot, useStore, Slim } = await import('/next/fixture.js')
      const cold = { ...s, running: false, status: 'closed' }
      useStore.setState({ data: { sessions: { [s.key]: cold } } })
      const item = { id: 'm1', text: "I'm off until tomorrow, next: the launcher", attachments: [], state: 'confirm',
        quote: { cost: 7.2, ctx: 900000, can_slim: true } }
      createRoot(document.querySelector('#root')).render(h(Slim, { s: cold, item, blocked: false, close: () => {} }))
    }, estimate(500000, 2))
    await page.locator('input[value="sdistill"]:checked').waitFor({ timeout: 5000 })
    assert.match(await page.locator('.slimwhy').innerText(), /a break/)
    await page.getByRole('button', { name: 'Smart distill…' }).click()
    await page.waitForTimeout(200)
    const goal = await page.evaluate((sid) => JSON.parse(localStorage.getItem('sess.distill.goal.' + sid)), SID)
    assert.match(goal, /Next goal: I'm off until tomorrow, next: the launcher$/)
    assert.equal(calls.filter(([n]) => n === 'send' || n === 'slim').length, 0)
    assert.deepEqual(errors, [])
    await page.close()
  }
  // 4. Cold-cache dialog, small session: As is preselected (saving under $1).
  {
    const { page, errors } = await open(async ({ s }) => {
      const { h, createRoot, useStore, Slim } = await import('/next/fixture.js')
      const cold = { ...s, running: false, status: 'closed', ctx: 200000, cost: { ...s.cost, turn_cold: 1.6 } }
      useStore.setState({ data: { sessions: { [s.key]: cold } } })
      const item = { id: 'm1', text: 'hi', attachments: [], state: 'confirm', quote: { cost: 1.6, ctx: 200000, can_slim: true } }
      createRoot(document.querySelector('#root')).render(h(Slim, { s: cold, item, blocked: false, close: () => {} }))
    }, { ...estimate(150000, 0), ctx: 200000, modes: { ...estimate(150000, 0).modes, asis: { ctx: 200000, cost: 1.6 } } })
    await page.locator('.slimwhy').waitFor({ timeout: 5000 })
    assert.equal(await page.locator('input[value="asis"]').isChecked(), true)
    assert.match(await page.locator('.slimwhy').innerText(), /under \$1/)
    assert.deepEqual(errors, [])
    await page.close()
  }
  // 5. The 85% card: Strip preselected (first strip), Slim now by a real click; Not now hides it.
  for (const action of ['Slim now', 'Not now']) {
    const { page, calls, errors } = await open(async ({ s }) => {
      const { h, createRoot, useStore, SlimNudge } = await import('/next/fixture.js')
      const full = { ...s, ctx: 870000 }
      useStore.setState({ data: { sessions: { [s.key]: full } } })
      createRoot(document.querySelector('#root')).render(h(SlimNudge, { s: full, blocked: false }))
    }, { ...estimate(450000, 0), ctx: 870000 })
    await page.getByText('87% full: slim now?').waitFor({ timeout: 5000 })
    await page.locator('.slim-nudge input[value="strip"]:checked').waitFor({ timeout: 5000 })
    await page.getByRole('button', { name: action }).click()
    await page.waitForTimeout(200)
    if (action === 'Slim now') assert.equal(calls.find(([n]) => n === 'slim')?.[1].slim, 'strip')
    else {
      assert.equal(await page.locator('.slim-nudge').count(), 0)
      assert.equal(await page.evaluate(() => localStorage.getItem('sess.slim-nudge.L')), '870000')
    }
    assert.deepEqual(errors, [])
    await page.close()
  }
  // 6. Settings: the switch posts the server setting.
  {
    const { page, calls, errors } = await open(async () => {
      const { h, createRoot, useStore, SettingsPage } = await import('/next/fixture.js')
      useStore.setState({ data: { sessions: {}, auto_slim: true } })
      createRoot(document.querySelector('#root')).render(h(SettingsPage))
    }, {})
    await page.getByText('Agent sessions slim themselves at 90% full').click()
    await page.waitForTimeout(200)
    assert.deepEqual(calls.find(([n]) => n === 'auto-slim')?.[1], { agents: false })
    assert.deepEqual(errors, [])
    await page.close()
  }
  // 7. Continue with a turn running: the work is listed and "Stop it and continue on B" sends stop_work.
  {
    const { page, calls, errors } = await open(async ({ s }) => {
      const { h, createRoot, useStore, Slim } = await import('/next/fixture.js')
      const busy = { ...s, status: 'busy' }
      useStore.setState({ data: { sessions: { [s.key]: busy }, dialogs: [] } })
      createRoot(document.querySelector('#root')).render(h(Slim, { s: busy, blocked: false, close: () => {}, destination: 'b' }))
    }, estimate(800000, 0))
    await page.getByText('Running now: the current turn.').waitFor({ timeout: 5000 })
    await page.locator('input[value="asis"]').click()
    await page.getByRole('button', { name: 'Stop it and continue on B' }).click()
    await page.waitForTimeout(200)
    const go = calls.find(([n, b]) => n === 'continue-account' && b?.mode)
    assert.equal(go?.[1].stop_work, true)
    assert.equal(go?.[1].ticket, 't-stop')
    assert.deepEqual(errors, [])
    await page.close()
  }
  // Trim: suggested when Strip frees little, with the readers' price; the box says what stays untouched and what is sent.
  {
    const est = { ...estimate(800000, 2), keep: 3, kept: 38572 }
    est.modes.stripmail = { ctx: 700000, cost: 5.6, mail: 0.4, count: 389 }
    est.modes.trim = { ctx: 330000, cost: 2.64, extra: 4.6 }
    const { page, calls, errors } = await open(async ({ s }) => {
      const { h, createRoot, useStore, Slim } = await import('/next/fixture.js')
      useStore.setState({ data: { sessions: { [s.key]: s } }, slim: s.sid })
      createRoot(document.querySelector('#root')).render(h(Slim, { s, blocked: false, close: () => {} }))
    }, est)
    await page.locator('input[value="trim"]:checked').waitFor({ timeout: 5000 })
    assert.match(await page.locator('#root').innerText(), /4\.60 to read it/)
    const box = page.locator('#slim-keep')
    assert.equal(await box.inputValue(), '3')
    assert.match(await page.locator('#root').innerText(), /prompts untouched \(39k\)/)
    if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT, fullPage: true })
    await box.fill('')
    assert.equal(await box.inputValue(), '')
    await box.fill('5')
    await page.waitForTimeout(700)
    assert.match(calls.filter(([n]) => n === 'slim-estimate').at(-1)[1], /keep=5/)
    await page.getByRole('button', { name: 'Resume' }).click()
    await page.waitForTimeout(200)
    const slim = calls.find(([name]) => name === 'slim')
    assert.deepEqual([slim?.[1].slim, slim?.[1].keep], ['trim', 5])
    await page.locator('input[value="asis"]').click().catch(() => {})
    assert.deepEqual(errors, [])
    await page.close()
  }
  // Mail changes both the quote and the submitted mode. An explicit opt out wins.
  for (const view of ['Slim', 'SlimNudge', 'ForkForTask']) {
    const est = estimate(800000, 1)
    est.modes.stripmail = { ctx: 400000, cost: 3.2, mail: .4, count: 15 }
    const { page, calls, errors } = await open(async ({ s, view }) => {
      const fixture = await import('/next/fixture.js')
      const { h, createRoot, useStore } = fixture
      useStore.setState({ data: { sessions: { [s.key]: s } } })
      createRoot(document.querySelector('#root')).render(h(fixture[view], { s, blocked: false, close: () => {} }))
    }, est, view)
    const toggle = page.getByRole('checkbox', { name: /Also remove agent mail/ })
    await toggle.waitFor({ timeout: 5000 })
    assert.equal(await toggle.isChecked(), true)
    assert.match(await page.locator('#root').innerText(), /400k/)
    await toggle.click()
    assert.match(await page.locator('#root').innerText(), /800k/)
    if (view !== 'Slim') await toggle.click()
    if (view === 'ForkForTask') await page.locator('textarea').fill('Review the example')
    const name = { Slim: 'Resume', SlimNudge: 'Slim now', ForkForTask: 'Fork' }[view]
    await page.getByRole('button', { name, exact: true }).click()
    await page.waitForTimeout(200)
    const body = calls.find(([n]) => n === (view === 'ForkForTask' ? 'fork' : 'slim'))?.[1]
    assert.equal(body?.mode ?? body?.slim, view === 'Slim' ? 'strip' : 'stripmail')
    assert.deepEqual(errors, [])
    await page.close()
  }
  console.log('slim-webkit: all checks passed')
} finally {
  await browser.close()
  await server.close()
}
