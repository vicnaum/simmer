// Run from ui with playwright-core installed. Optional CARDS_OUTPUT receives the panel screenshots.
// No backend. All names, cards and deliveries are synthetic.
import assert from 'node:assert/strict'
import * as playwright from 'playwright-core'
import { createServer } from 'vite'

const server = await createServer({
  plugins: [{
    name: 'card-test',
    resolveId: (id) => id === '/fixture.js' ? process.cwd() + id : null,
    load: (id) => id === process.cwd() + '/fixture.js' ? `
      export { createElement as h } from 'react'
      export { createRoot } from 'react-dom/client'
      export { useStore } from './src/store'
      export { Questions, AskParts } from './src/Asks'
      import './src/style.css'
    ` : null,
  }],
  server: { host: '127.0.0.1', port: 0 },
})
await server.listen()
const browser = await playwright[process.env.BROWSER || 'webkit'].launch()
try {
  for (const theme of ['light', 'dark']) {
    const page = await browser.newPage({ colorScheme: theme, viewport: { width: 1100, height: 860 } })
    page.setDefaultTimeout(5000)
    const errors = [], sent = [], marks = []
    page.on('pageerror', (error) => errors.push(error))
    await page.route('**/api/**', (route) => {
      const body = route.request().postDataJSON()
      if (route.request().url().endsWith('/send')) {
        sent.push(body)
        return route.fulfill({ json: { item: { id: body.client_id, text: body.text, state: 'handed', created: Date.now() / 1000 }, outbox_sid: 'demo' } })
      }
      if (route.request().url().endsWith('/ask')) marks.push(body)
      return route.fulfill({ json: { ok: true } })
    })
    await page.route('**/next/', (route) => route.fulfill({ contentType: 'text/html',
      body: '<main id="main" style="width:100vw;height:100vh"></main>' }))
    await page.goto(server.resolvedUrls.local[0])
    await page.evaluate(async () => {
      const { h, createRoot, useStore, Questions, AskParts } = await import('/next/fixture.js')
      const card = (kind, question, options = []) => ({ kind, question, options, status: 'open', sid: 'demo', id: 'release', pos: 1, ts: 1, at: 1 })
      const asks = [
        card('decision', 'Exports use JSON.\n- Instead of CSV\n- Because nested fields stay intact'),
        card('ask', 'Which build should I publish?', [{ label: 'Preview', note: 'Testers only' }, { label: 'Stable', note: 'Everyone' }]),
        card('todo', 'Sign in to the store.\n- Open https://example.com/login\n- Select Stay signed in'),
      ]
      const s = { sid: 'demo', key: 'demo', kind: 'bg', cli: 'claude', running: true, asks }
      useStore.setState({ data: { sessions: { demo: s } }, selected: 'demo' })
      createRoot(document.querySelector('main')).render(h('div', { className: 'chat-row' },
        h('div', { className: 'conv', style: { padding: 30 } }, h(AskParts, { parts: asks, pos: 1 })),
        h(Questions, { s })))
    })
    const panel = page.locator('.questions')
    const button = (name) => panel.getByRole('button', { name, exact: true })
    await button('Done!').waitFor()
    assert.deepEqual(await panel.locator('.card-heading').allTextContents(), ['To do 1', 'Questions 1', 'Decisions 1All seen'])
    assert.equal(await panel.locator('.todo li a').getAttribute('href'), 'https://example.com/login')
    const contrasts = await panel.evaluate((node) => {
      const luminance = (rgb) => rgb.match(/\d+/g).map((v) => {
        const c = +v / 255
        return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
      }).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0)
      return [...node.querySelectorAll('.card-heading, .ask')].map((el) => {
        const ink = luminance(getComputedStyle(el).color)
        const bg = luminance(getComputedStyle(el.matches('.ask') ? el : node).backgroundColor)
        return (Math.max(ink, bg) + 0.05) / (Math.min(ink, bg) + 0.05)
      })
    })
    assert.ok(Math.min(...contrasts) >= 4.5, contrasts.join(', '))
    console.log(theme, 'minimum heading and card contrast', Math.min(...contrasts))
    if (process.env.CARDS_OUTPUT) await panel.screenshot({ path: process.env.CARDS_OUTPUT + '/cards-' + theme + '.png' })
    await page.locator('.decision-summary').click()
    await page.locator('.conv .decision').getByText('Instead of CSV').waitFor()
    await button('Fold').click()
    await page.locator('.questions-strip').click()
    await button('Challenge…').click()
    await panel.getByLabel('Your challenge').fill('Keep CSV.')
    if (theme === 'light') await button('Done!').click()
    else {
      await panel.getByLabel('Comment').fill('Ready.')
      await button('Done, with comment').waitFor()
      await panel.getByLabel('Comment').press('Meta+Enter')
    }
    await panel.locator('.questions-past').click()
    await button('Reopen').click()
    await button('Done!').waitFor()
    assert.equal(sent[0].text, 'Done: "Sign in to the store." (release)' + (theme === 'dark' ? ': Ready.' : ''))
    assert.equal(marks[0].id, 'todo:release')
    const action = theme === 'light' ? 'Not needed' : "Don't want to"
    await Promise.all([page.waitForResponse('**/api/send'), panel.locator('.todo').getByText(action).click()])
    assert.equal(sent[1].text, (theme === 'light' ? 'Not needed' : "Won't do") + ': "Sign in to the store." (release)')
    await button('Reopen').click()
    await button('Done!').waitFor()
    if (theme === 'light') {
      await panel.getByText('Preview', { exact: true }).click()
      await Promise.all([page.waitForResponse('**/api/send'), panel.locator('footer button').click()])
      await page.locator('.conv .decision.settled').waitFor()
      assert.match(sent[2].text, /Challenged your decision "Exports use JSON." \(release\): Keep CSV./)
      assert.match(sent[2].text, /Answer to "Which build should I publish\?"/)
    } else {
      await panel.locator('.todo').getByText('Hide').click()
      await button('Done').click()
      await page.locator('.questions-strip').click()
      await button('All seen').click()
      await panel.waitFor({ state: 'hidden' })
      assert.equal(sent.length, 2)
    }
    assert.deepEqual(errors, [])
    await page.close()
    console.log(theme, 'passed')
  }
} finally {
  await browser.close()
  await server.close()
}
