// Run from ui with playwright-core installed. Synthetic sessions and HTTP responses only.
import assert from 'node:assert/strict'
import * as playwright from 'playwright-core'
import { createServer } from 'vite'

const server = await createServer({
  plugins: [{
    name: 'sessions-test',
    resolveId: (id) => id === '/fixture.js' ? process.cwd() + id : null,
    load: (id) => id === process.cwd() + '/fixture.js' ? `
      export { createElement as h } from 'react'
      export { createRoot } from 'react-dom/client'
      export { useStore } from './src/store'
      export { Questions } from './src/Asks'
      export { SessionOffer } from './src/Composer'
      export { DockPanel, Modal } from './src/Panels'
      import './src/style.css'
    ` : null,
  }],
  server: { host: '127.0.0.1', port: 0 },
})
await server.listen()
const browser = await playwright[process.env.BROWSER || 'webkit'].launch()
try {
  for (const kind of ['interactive', 'bg', 'bg-shell', 'bg-safe', 'move-failed', 'bg-failed', 'dismissed-failed', 'busy', 'waiting', 'dismiss', 'codex']) {
    const page = await browser.newPage()
    page.setDefaultTimeout(15000)
    const calls = [], errors = []
    let fail
    const stopped = new Promise(resolve => { fail = resolve })
    page.on('pageerror', e => errors.push(e))
    await page.route('**/api/**', async route => {
      if (route.request().url().includes('/api/step?')) return route.fulfill({ json: { step: null } })
      const { token, step, ...body } = route.request().postDataJSON()
      if (body.sid === 'demo') assert.match(step, /^[a-f0-9-]{36}$/)
      calls.push([route.request().url().split('/').pop(), body])
      if (route.request().url().endsWith('/send')) return route.fulfill({ json: {
        item: { id: body.client_id, text: body.text, state: 'handed', created: Date.now() / 1000 }, outbox_sid: body.sid,
      } })
      if (kind.endsWith('-failed') && !body.recover) {
        await stopped
        return route.fulfill({ status: 400, json: { error: 'Claude could not start. The conversation is saved.' } })
      }
      if (kind === 'bg-safe') return route.fulfill({ json: { ok: true, sid: 'demo', mode: 'plan' } })
      return route.fulfill({ json: { ok: true, sid: 'demo', mode: 'plan', ticket: 't', current: 'plan', risks: ['Build docs'] } })
    })
    await page.route('**/next/', route => route.fulfill({ contentType: 'text/html', body: '<main id="main" style="width:100vw;height:100vh"></main>' }))
    await page.goto(server.resolvedUrls.local[0])
    await page.evaluate(async kind => {
      const { h, createRoot, useStore, SessionOffer, DockPanel, Modal, Questions } = await import('/next/fixture.js')
      if (kind === 'codex') {
        const sid = 'codex:demo'
        const s = { sid, key: sid, cli: 'codex', kind, running: true, status: 'idle', asks: [
          { sid, id: 'release', question: 'Which build?', options: [{ label: 'Preview' }, { label: 'Stable' }],
            status: 'open', pos: 1, ts: 1, at: 1 },
        ] }
        const data = { sessions: { [sid]: s }, dialogs: [] }
        useStore.setState({ data, server: data, selected: sid })
        createRoot(document.querySelector('main')).render(h(Questions, { s }))
        return
      }
      const s = { sid: 'demo', key: 'demo', kind, cli: 'claude', running: true, job: 'j', account: 'b',
        status: kind === 'bg-shell' ? 'shell' : ['busy', 'waiting'].includes(kind) ? kind : 'idle' }
      useStore.setState({ data: { sessions: { demo: s }, dialogs: [] }, selected: 'demo' })
      const root = createRoot(document.querySelector('main'))
      function Session() {
        const s = useStore(st => st.data.sessions.demo)
        return h('div', null, h(SessionOffer, { s, terminal: s.running && !kind.startsWith('bg') }),
          h(DockPanel, { s }), h(Modal))
      }
      if (kind === 'dismissed-failed') {
        localStorage.setItem('sess.session-offer:demo', 'true')
        useStore.setState({ panel: { kind: 'move', key: 'demo' } })
      }
      root.render(h(Session))
      window.stopSession = () => useStore.setState({ data: { sessions: { demo: { ...s, running: false } }, dialogs: [] } })
      window.examples = () => {
        useStore.setState({ conversions: { stopped: { error: 'Claude could not start. The conversation is saved.' } } })
        root.render(h('div', { id: 'examples', style: { padding: 18, width: 900 } },
          h(SessionOffer, { s, terminal: true }),
          h(SessionOffer, { s: { ...s, sid: 'background' }, terminal: false }),
          h(SessionOffer, { s: { ...s, sid: 'stopped', running: false }, terminal: false })))
      }
    }, kind)
    const button = name => page.getByRole('button', { name, exact: true })
    if (kind === 'codex') {
      await page.getByText('Stable', { exact: true }).click()
      await Promise.all([page.waitForResponse('**/api/send'), page.locator('footer button').click()])
      const [name, body] = calls[0]
      assert.equal(name, 'send')
      assert.equal(body.sid, 'codex:demo')
      assert.equal(body.asks.answers.release.pick, 'Stable')
    } else if (kind === 'interactive') {
      await Promise.all([page.waitForResponse('**/api/move'), button('Continue it here').click()])
      assert.equal(await button('Confirm move').count(), 0)
      assert.deepEqual(calls, [['move', { sid: 'demo' }]])
    } else if (kind.endsWith('-failed')) {
      if (kind === 'dismissed-failed') {
        await button('Confirm move').click()
        await page.evaluate(() => window.stopSession())
      } else {
        const action = button(kind === 'move-failed' ? 'Continue it here' : 'Restart with Simmer’s features')
        await action.click()
        await page.locator('.session-offer [role=status]').waitFor()
        assert(await action.isDisabled())
        await page.evaluate(() => window.stopSession())
        await page.locator('.session-offer [role=status]').waitFor()
      }
      fail()
      await page.getByRole('alert').waitFor()
      assert.match(await page.getByRole('alert').innerText(), /Claude could not start/)
      await Promise.all([page.waitForResponse('**/api/resume'), button('Start again').click()])
      assert.deepEqual(calls[1], ['resume', { sid: 'demo', recover: true }])
      await page.locator('.session-offer').waitFor({ state: 'hidden' })
    } else if (kind === 'bg-safe') {
      await Promise.all([page.waitForResponse('**/api/restart'), button('Restart with Simmer’s features').click()])
      await page.getByRole('status').waitFor({ state: 'hidden' })
      assert.equal(await page.locator('dialog').count(), 0)
      assert.deepEqual(calls, [['restart', { sid: 'demo', job: 'j', account: 'b', repair: true, start: true }]])
    } else if (kind === 'bg' || kind === 'bg-shell') {
      await button('Restart with Simmer’s features').click()
      await page.getByText(/Build docs/).waitFor()
      assert(await page.locator('#restart-mode').isDisabled())
      assert(await button('Restart').isDisabled())
      await page.getByRole('checkbox').check()
      await button('Restart').click()
      await page.locator('dialog').waitFor({ state: 'hidden' })
      const target = { sid: 'demo', job: 'j', account: 'b', repair: true }
      assert.deepEqual(calls, [['restart', { ...target, start: true }], ['restart', { ...target, mode: 'plan', ticket: 't', confirm: true }]])
    } else if (kind === 'dismiss') {
      await button('Not now').click()
      await page.locator('.session-offer').waitFor({ state: 'hidden' })
      assert.equal(await page.evaluate(() => localStorage.getItem('sess.session-offer:demo')), 'true')
    } else {
      assert(await button('Continue it here').isDisabled())
      assert.match(await page.getByRole('status').innerText(), kind === 'busy' ? /idle/ : /dialog/)
    }
    if (kind === 'interactive' && process.env.CARDS_OUTPUT) {
      await page.evaluate(() => window.examples())
      for (const colorScheme of ['light', 'dark']) {
        await page.emulateMedia({ colorScheme })
        await page.locator('#examples').screenshot({ path: process.env.CARDS_OUTPUT + '/sessions-' + colorScheme + '.png' })
      }
    }
    assert.deepEqual(errors, [])
    console.log(kind, 'passed')
    await page.close()
  }
} finally {
  await browser.close()
  await server.close()
}
