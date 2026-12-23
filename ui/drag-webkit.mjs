// Run from ui with playwright-core and its WebKit installed. No Simmer backend. (npm install --no-save playwright-core)
import assert from 'node:assert/strict'
import { webkit } from 'playwright-core'
import { createServer } from 'vite'

const server = await createServer({
  plugins: [
    {
      name: 'row-test',
      resolveId: (id) => (id === '/fixture.js' ? process.cwd() + id : null),
      load: (id) =>
        id === process.cwd() + '/fixture.js'
          ? `
    import {createElement as h} from 'react'
    import {createRoot} from 'react-dom/client'
    import {useStore} from './src/store'
    import {SessionRow} from './src/Row'
    import {dragHandlers} from './src/drag'
    import './src/style.css'
    export {h, createRoot, useStore, SessionRow, dragHandlers}
  `
          : null,
    },
  ],
  server: { host: '127.0.0.1', port: 0 },
})
await server.listen()
const browser = await webkit.launch()
try {
  for (const cli of ['codex', 'claude'])
    for (const [target, cwd] of [
      ['.ph', '/p'],
      ['.ph', '/p/w'],
      ['.item:not(.kid)', '/p'],
    ]) {
      const page = await browser.newPage()
      page.on('pageerror', console.error)
      const calls = []
      await page.route('**/api/**', (route) => {
        calls.push([route.request().url().split('/').pop(), route.request().postDataJSON()])
        return route.fulfill({ json: { ok: true } })
      })
      await page.route('**/next/', (route) =>
        route.fulfill({ contentType: 'text/html', body: '<div id="root" style="width:330px"></div>' }),
      )
      await page.goto(server.resolvedUrls.local[0])
      await page.evaluate(
        async ({ cli, cwd }) => {
          const { h, createRoot, useStore, SessionRow, dragHandlers } = await import('/next/fixture.js')
          const row = (key) => ({
            key,
            sid: key,
            title: key + ' session',
            cwd: '/p',
            cli,
            state: 'active',
            running: true,
          })
          const data = {
            sessions: {
              lead: row('lead'),
              kid: { ...row('kid'), cwd, parent: 'other', parent_chosen: true, role: 'worker' },
            },
          }
          useStore.setState({ data, server: data })
          createRoot(document.querySelector('#root')).render(
            h(
              'div',
              { ...dragHandlers, className: 'proj', 'data-p': '/p' },
              h('div', { className: 'ph' }, 'Project'),
              h(SessionRow, { branch: 'kid', kid: true }),
              h(SessionRow, { branch: 'lead' }),
            ),
          )
        },
        { cli, cwd },
      )
      const from = await page.locator('.kid a').first().boundingBox({ timeout: 3000 })
      const to = await page.locator(target).boundingBox()
      await page.mouse.move(from.x + 10, from.y + from.height / 2)
      await page.mouse.down()
      await page.mouse.move(to.x + 100, to.y + to.height / 2, { steps: 18 })
      await page.waitForTimeout(100)
      await page.mouse.up()
      await page.waitForTimeout(150)
      assert.equal(await page.evaluate(() => getSelection().toString()), '')
      assert.deepEqual(calls, [
        [
          'parent',
          { key: 'kid', parent: target === '.ph' ? null : 'lead', ...(target === '.ph' && { standalone: true }) },
        ],
      ])
      await page.close()
    }
} finally {
  await browser.close()
  await server.close()
}
