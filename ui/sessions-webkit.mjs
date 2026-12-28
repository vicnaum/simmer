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
  for (const kind of ['interactive', 'bg', 'busy', 'waiting', 'dismiss']) {
    const page = await browser.newPage()
    page.setDefaultTimeout(5000)
    const calls = [], errors = []
    page.on('pageerror', e => errors.push(e))
    await page.route('**/api/**', route => {
      const { token, ...body } = route.request().postDataJSON()
      calls.push([route.request().url().split('/').pop(), body])
      return route.fulfill({ json: { ok: true, sid: 'demo', mode: 'plan', ticket: 't', current: 'plan', risks: ['Build docs'] } })
    })
    await page.route('**/next/', route => route.fulfill({ contentType: 'text/html', body: '<main></main>' }))
    await page.goto(server.resolvedUrls.local[0])
    await page.evaluate(async kind => {
      const { h, createRoot, useStore, SessionOffer, DockPanel, Modal } = await import('/next/fixture.js')
      const s = { sid: 'demo', key: 'demo', kind, cli: 'claude', running: true, job: 'j', account: 'b',
        status: ['busy', 'waiting'].includes(kind) ? kind : 'idle' }
      useStore.setState({ data: { sessions: { demo: s }, dialogs: [] }, selected: 'demo' })
      createRoot(document.querySelector('main')).render(h('div', null, h(SessionOffer, { s, terminal: kind !== 'bg' }),
        h(DockPanel, { s }), h(Modal)))
    }, kind)
    const button = name => page.getByRole('button', { name, exact: true })
    if (kind === 'interactive') {
      await button('Continue it here').click()
      await Promise.all([page.waitForResponse('**/api/move'), button('Confirm move').click()])
      assert.deepEqual(calls, [['move', { sid: 'demo' }]])
    } else if (kind === 'bg') {
      await button('Restart with Simmer’s features').click()
      await page.getByText(/Build docs/).waitFor()
      assert(await page.locator('#restart-mode').isDisabled())
      assert(await button('Restart').isDisabled())
      await page.getByRole('checkbox').check()
      await button('Restart').click()
      await page.locator('dialog').waitFor({ state: 'hidden' })
      const target = { sid: 'demo', job: 'j', account: 'b', repair: true }
      assert.deepEqual(calls, [['restart', target], ['restart', { ...target, mode: 'plan', ticket: 't', confirm: true }]])
    } else if (kind === 'dismiss') {
      await button('Not now').click()
      await page.locator('.session-offer').waitFor({ state: 'hidden' })
      assert.equal(await page.evaluate(() => localStorage.getItem('session-offer:demo')), 'true')
    } else {
      assert(await button('Continue it here').isDisabled())
      assert.match(await page.getByRole('status').innerText(), kind === 'busy' ? /idle/ : /dialog/)
    }
    assert.deepEqual(errors, [])
    console.log(kind, 'passed')
    await page.close()
  }
} finally {
  await browser.close()
  await server.close()
}
