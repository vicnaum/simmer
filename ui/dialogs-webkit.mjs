// Run from ui with playwright-core installed: closing a question by button and by Esc. No backend, synthetic data.
import assert from 'node:assert/strict'
import * as playwright from 'playwright-core'
import { createServer } from 'vite'

const server = await createServer({
  plugins: [{
    name: 'dialog-test',
    resolveId: (id) => id === '/fixture.js' ? process.cwd() + id : null,
    load: (id) => id === process.cwd() + '/fixture.js' ? `
      export { createElement as h } from 'react'
      export { createRoot } from 'react-dom/client'
      export { useStore } from './src/store'
      export { Dialogs } from './src/Dialogs'
      import './src/style.css'
    ` : null,
  }],
  server: { host: '127.0.0.1', port: 0 },
})
await server.listen()
const browser = await playwright[process.env.BROWSER || 'webkit'].launch()
try {
  // [what is open, how it is closed, the calls it makes]
  const cases = [
    ['terminal', 'button', [['key', { sid: 'demo', key: 'esc', dismiss: true }]]],
    ['terminal', 'esc', [['key', { sid: 'demo', key: 'esc', dismiss: true }]]],
    ['unreadable', 'esc', [['key', { sid: 'demo', key: 'esc', dismiss: true }]]],
    ['hook', 'esc', [['answer', { id: 'd1', action: 'deny', message: 'The user declined to answer.' }]]],
    ['chosen', 'esc', []],
    ['permission', 'esc', []],
  ]
  for (const [open, how, expected] of cases) {
    const page = await browser.newPage()
    page.setDefaultTimeout(5000)
    const calls = [], errors = []
    page.on('pageerror', (e) => errors.push(e))
    await page.route('**/api/**', (route) => {
      const url = new URL(route.request().url()), name = url.pathname.split('/').pop()
      if (name === 'screen-question') return route.fulfill({ json: { question: open === 'unreadable' ? null
        : { text: '', question: 'Which build?', options: ['Preview', 'Stable'], selected: 0, fingerprint: 'f' } } })
      calls.push([name, route.request().postDataJSON()])
      return route.fulfill({ json: { ok: true } })
    })
    await page.route('**/next/', (route) => route.fulfill({ contentType: 'text/html', body: '<main id="main"></main><textarea id="input"></textarea>' }))
    await page.goto(server.resolvedUrls.local[0])
    await page.evaluate(async (open) => {
      const { h, createRoot, useStore, Dialogs } = await import('/next/fixture.js')
      const s = { sid: 'demo', key: 'demo', kind: 'bg', cli: 'claude', running: true, status: 'waiting', job: 'j', sess_hooks: true }
      const dialogs = ['hook', 'chosen'].includes(open) ? [{ id: 'd1', sid: 'demo', tool: 'AskUserQuestion', input: { questions: [{ question: 'Which?', options: [{ label: 'A' }, { label: 'B' }] }] } }]
        : open === 'permission' ? [{ id: 'd1', sid: 'demo', tool: 'Bash', input: { command: 'ls' } }] : []
      useStore.setState({ data: { sessions: { demo: s }, dialogs }, selected: 'demo' })
      createRoot(document.querySelector('main')).render(h(Dialogs, { s }))
    }, open)
    await page.getByRole('button', { name: { terminal: 'Close', unreadable: 'Close', hook: 'Decline', chosen: 'Decline', permission: 'Deny' }[open], exact: true }).waitFor()
    if (open === 'chosen') await page.getByRole('button', { name: 'A', exact: true }).click()
    if (how === 'button') await page.getByRole('button', { name: 'Close', exact: true }).click()
    else {
      await page.locator('#input').focus()
      await page.keyboard.press('Escape')
    }
    await page.waitForTimeout(300)
    const token = ({ token, ...body }) => body
    assert.deepEqual(calls.map(([name, body]) => [name, token(body)]), expected, open + ' ' + how)
    assert.deepEqual(errors, [])
    if (process.env.CARDS_OUTPUT && open === 'terminal' && how === 'button') await page.screenshot({ path: process.env.CARDS_OUTPUT + '/dialog.png' })
    await page.close()
    console.log(open, how, 'passed')
  }
} finally {
  await browser.close()
  await server.close()
}
