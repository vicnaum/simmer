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
      export { SessionRow } from './src/Row'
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
  for (const theme of ['light', 'dark']) for (const reports of [false, true]) {
    const page = await browser.newPage({ colorScheme: theme, viewport: { width: reports ? 1330 : 1100, height: reports ? 920 : 860 } })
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
    await page.evaluate(async (reports) => {
      const { h, createRoot, useStore, Questions, AskParts, SessionRow } = await import('/next/fixture.js')
      const card = (kind, question, options = []) => ({ kind, question, options, status: 'open', sid: 'demo', id: 'release', pos: 1, ts: 1, at: 1 })
      const asks = [
        card('decision', 'Exports use JSON.\n- Instead of CSV\n- Because nested fields stay intact'),
        card('ask', 'Which build should I publish?', [{ label: 'Preview', note: 'Testers only' }, { label: 'Stable', note: 'Everyone' }]),
        card('todo', 'Sign in to the store.\n- Open https://example.com/login\n- Select Stay signed in'),
      ]
      const report = { ...card('report', 'The preview is public.\n- Checked the download and installation'), ts: 2, at: 2, state: 'finished' }
      if (reports) asks.push(report)
      const s = { sid: 'demo', key: 'demo', kind: 'bg', cli: 'claude', running: true, asks }
      const now = Date.now() / 1000 + 1
      const attention = { rule: 1, work: now, answer: 0 }
      const row = (key, title, last_prompt, extra = {}) => ({
        ...s, sid: key, key, title, last_prompt, status: 'idle', state: 'active', cwd: '/p', asks: [], attention, ...extra,
      })
      const rows = [
        row('answer', 'Build tools', 'Which build is faster?', { attention: { ...attention, answer: now } }),
        row('report', 'Preview release', 'Publish the preview', { asks: [{ ...report, ts: now }] }),
        row('mail', 'Localization', 'Check the translations'),
        row('broken', 'Import', 'Load the test catalog', { failed: 'limit' }),
        row('waiting', 'Signing', 'Sign the installer', { status: 'waiting' }),
      ]
      const data = { sessions: { demo: s, ...Object.fromEntries(rows.map((r) => [r.key, r])) } }
      useStore.setState({ data, server: data, selected: 'demo' })
      const main = document.querySelector('main')
      if (reports) {
        const aside = document.createElement('aside')
        main.before(aside)
        document.body.style.display = 'flex'
        main.style.width = '1010px'
        aside.style.width = '320px'
        aside.style.padding = '16px 10px'
        createRoot(aside).render(h('div', { className: 'proj' },
          h('div', { className: 'ph' }, 'Distribution'),
          ...rows.map((r) => h(SessionRow, { key: r.key, branch: r.key, waiting: r.status === 'waiting' }))))
      }
      const root = createRoot(main)
      const render = (s) => root.render(h('div', { className: 'chat-row' },
        h('div', { className: 'conv', style: { padding: 30 } }, h('div', null,
          h(AskParts, { parts: asks.slice(0, 3), pos: 1 }),
          reports && h('div', { style: { height: 900 } }),
          reports && h(AskParts, { parts: [report], pos: 1, sid: s.sid }))),
        h(Questions, { s })))
      render(s)
      window.addCard = (away) => render(away ? s : { ...s, asks: [...asks, { ...card('report', 'The import is through.'), id: 'import', ts: 3, at: 3, state: 'finished' }] })
    }, reports)
    const panel = page.locator('.questions')
    const button = (name) => panel.getByRole('button', { name, exact: true })
    await button('Done!').waitFor()
    assert.deepEqual(await panel.locator('.card-heading').allTextContents(), ['To do 1', 'Questions 1', ...(reports ? ['Reports 1All seen'] : []), 'Decisions 1All seen'])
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
    if (reports) {
      await page.locator('.item.unread').first().waitFor()
      assert.deepEqual(await page.locator('.item.unread').evaluateAll((els) => els.map((el) => el.dataset.sid)), ['answer', 'report'])
      assert.equal(await page.locator('.item .quiet-dot').getAttribute('data-tip'), 'Worked on without you. Nothing for you yet')
      assert.equal(await page.locator('.item.failed').count(), 1)
      assert.equal(await page.locator('.item.waits').count(), 1)
      await page.evaluate(() => document.getAnimations().forEach((a) => {
        a.pause()
        a.currentTime = Number(a.effect.getTiming().duration) / 2
      }))
      await page.waitForTimeout(750)
      assert.equal(marks.length, 0)
      if (process.env.CARDS_OUTPUT) await page.screenshot({ path: process.env.CARDS_OUTPUT + '/reports-' + theme + '.png' })
      if (theme === 'light') {
        await button('Reply…').click()
        await panel.getByLabel('Your reply').fill('Publish the notes.')
        await Promise.all([page.waitForResponse('**/api/send'), panel.locator('footer button').click()])
        assert.equal(sent[0].text, 'About your report "The preview is public." (release): Publish the notes.')
        assert.ok(sent[0].asks.answers['report:release'])
      } else {
        await panel.locator('.report').getByText('Go to').click()
        await panel.locator('.report').waitFor({ state: 'hidden' })
        assert.equal(marks[0].id, 'report:release')
        assert.equal(marks[0].expected_ts, 2)
        assert.equal(sent.length, 0)
      }
      assert.deepEqual(errors, [])
      await page.close()
      console.log(theme, 'reports passed')
      continue
    }
    if (process.env.CARDS_OUTPUT) await panel.screenshot({ path: process.env.CARDS_OUTPUT + '/cards-' + theme + '.png' })
    await page.locator('.decision-summary').click()
    await page.locator('.conv .decision').getByText('Instead of CSV').waitFor()
    await button('Fold').click()
    await page.locator('.questions-strip').waitFor()
    await page.evaluate(() => window.addCard())
    await panel.getByText('The import is through.').waitFor() // a new card opens a folded list
    await page.evaluate(() => window.addCard(true)) // that one settled: folded again, as the user left it
    await page.locator('.questions-strip').click()
    await page.setViewportSize({ width: 800, height: 860 })
    await page.locator('.questions.over').waitFor() // beside a narrow chat it is open too
    await page.setViewportSize({ width: 1100, height: 860 })
    await button('Challenge…').click()
    await panel.getByLabel('Your challenge').fill('Keep CSV.')
    if (theme === 'light') await button('Done!').click()
    else {
      await panel.getByLabel('Comment').fill('Ready.')
      await button('Done, with comment').waitFor()
      await button('Not needed, with comment').waitFor()
      await button("Don't want to, with comment").waitFor()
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
    await panel.getByText('Stable', { exact: true }).click()
    await page.mouse.move(5, 5)
    const answered = panel.locator('.ask.prepared', { hasText: 'Which build' })
    await answered.getByText('Answered, not sent yet').waitFor()
    await page.waitForTimeout(300)
    assert.equal(await answered.evaluate((el) => getComputedStyle(el).opacity), '0.6')
    if (process.env.CARDS_OUTPUT) await panel.screenshot({ path: process.env.CARDS_OUTPUT + '/prepared-' + theme + '.png' })
    await answered.hover()
    await page.waitForTimeout(300)
    assert.equal(await answered.evaluate((el) => getComputedStyle(el).opacity), '1')
    await panel.getByText('Stable', { exact: true }).click()
    assert.equal(await panel.locator('.ask.prepared', { hasText: 'Which build' }).count(), 0)
    if (theme === 'light') {
      await panel.getByText('Preview', { exact: true }).click()
      await Promise.all([page.waitForResponse('**/api/send'), panel.locator('footer button').click()])
      await page.locator('.conv .decision.settled').waitFor()
      assert.match(sent[2].text, /Challenged your decision "Exports use JSON." \(release\): Keep CSV./)
      assert.match(sent[2].text, /Answer to "Which build should I publish\?"/)
    } else {
      await panel.locator('.todo').getByText('Hide').click()
      await button('Done').click()
      await button('All seen').click()
      await panel.waitFor({ state: 'hidden' })
      assert.equal(sent.length, 2)
      // Nothing is open any more: the settled ones stay within reach, the latest first.
      await page.locator('.questions-strip').getByText(/Past cards \d/).waitFor()
      if (process.env.CARDS_OUTPUT) await page.screenshot({ path: process.env.CARDS_OUTPUT + '/past-strip.png' })
      await page.locator('.questions-strip').click()
      await panel.locator('.ask.settled').first().waitFor()
      assert.match(await panel.locator('.ask.settled').first().innerText(), /Exports use JSON/)
      if (process.env.CARDS_OUTPUT) await page.screenshot({ path: process.env.CARDS_OUTPUT + '/past-open.png' })
      await button('Fold').click()
      await page.locator('.questions-strip').click()
      await panel.locator('.ask.settled').first().getByText('Reopen').click()
      await panel.locator('.card-heading', { hasText: 'Decisions 1' }).waitFor()
    }
    assert.deepEqual(errors, [])
    await page.close()
    console.log(theme, 'passed')
  }
} finally {
  await browser.close()
  await server.close()
}
