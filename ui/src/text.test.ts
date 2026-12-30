import { droppedPaths } from './text'
import { expect, test } from 'vitest'
import { md, renderPromptText, sentPaths } from './text'
import { finalAnswers, collapsePokes } from './turns'

// Same list cases and expected markup as WebMarkdownListTest in test_server.py.
test.each(['\n', '\r\n'])('numbering after headings %j', (sep) => {
  expect(md(['## Status', '4. First', '5. Second'].join(sep))).toBe(
    '<h3>Status</h3><ol start="4"><li>First</li><li>Second</li></ol>',
  )
})
test('marker changes start a new list', () => {
  expect(md('6. Waiting:\n- Shell\n* Worker\n7. Complete')).toBe(
    '<ol start="6"><li>Waiting:</li></ol><ul><li>Shell</li><li>Worker</li></ul><ol start="7"><li>Complete</li></ol>',
  )
})
test.each(['\n', '\n\n'])('nested bullets %j', (gap) => {
  expect(md('4. First\n5. Second\n6. Waiting:' + gap + '   - Shell\n   * Worker\n7. Complete')).toBe(
    '<ol start="4"><li>First</li><li>Second</li><li>Waiting:<ul><li>Shell</li><li>Worker</li></ul></li><li>Complete</li></ol>',
  )
})
test('escaping, file citations and quotes', () => {
  expect(md('[read](./a%20b.md:20) [0](ctx)')).toContain('data-path="./a b.md"')
  expect(md('[link](https://example.com)')).toContain('rel="noopener noreferrer"')
  expect(md('[label](javascript:alert(1)) <script>x</script>')).not.toMatch(/href="javascript:|<script>/)
  expect(renderPromptText('> <img>\n> literal **text**')).toContain(
    '<blockquote>&lt;img&gt;<br>literal **text**</blockquote>',
  )
})
test('keepalive does not start a new human turn', () => {
  const rows = ['prompt', 'text', 'peer', 'thinking', 'text', 'peer', 'text'].map((k, pos) => ({
    k,
    pos,
    ts: 0,
    text: ['hi', 'answer', '[agent-chat keepalive]', '', 'KEEPALIVE: stop', 'mail', 'peer answer'][pos],
  }))
  expect([...finalAnswers(rows, false)]).toEqual([1, 6])
  expect([...finalAnswers(rows.slice(0, 5), true)]).toEqual([])
  expect(collapsePokes(rows)[2]).toMatchObject({ k: 'poke', stops: 1 })
})
test('bundle names and single route segments stay plain in replies and prompts', () => {
  for (const render of [md, renderPromptText]) {
    expect(render('Sess.app /next')).not.toContain('<a ')
    expect(render('https://sess.app')).toContain('href="https://sess.app"')
    expect(render('/tmp/demo.md')).toContain('data-path="/tmp/demo.md"')
  }
})

test('several dropped files get a line each, one stays in the line', () => {
  expect(droppedPaths('see', ['/a'], 'now')).toBe(' /a ')
  expect(droppedPaths('', ['/a', "'/b c'", '/d'], '')).toBe("/a\n'/b c'\n/d\n")
  expect(droppedPaths('compare these:', ['/a', '/b'], 'and tell me')).toBe('\n/a\n/b\n')
  expect(droppedPaths('compare these:\n', ['/a', '/b'], '\nand tell me')).toBe('/a\n/b')
})
test('an answer after a finished background task is still yours', () => {
  const rows = ['prompt', 'text', 'notify', 'text', 'peer', 'text', 'notify', 'text'].map((k, pos) => ({ k, pos, ts: 0, text: 'x' }))
  expect([...finalAnswers(rows, false)]).toEqual([1, 3, 7])
  expect([...finalAnswers(rows.slice(0, 4), true)]).toEqual([1])
})
test('the last answer before the session went idle is green, whoever started the turn', () => {
  // [kind, seconds, text]
  const at = (list: [string, number, string?][]) =>
    list.map(([k, s, text = 'x'], pos) => ({ k, pos, text, ts: new Date(1.7e12 + s * 1000).toISOString() }))
  const run = at([
    ['prompt', 0], ['text', 10], // yours
    ['peer', 100], ['text', 110], // then idle for a while
    ['peer', 400], ['text', 410], ['tool', 411], ['result', 412], ['text', 420], // next mail was already waiting
    ['peer', 422], ['text', 430],
  ])
  const green = (rows: ReturnType<typeof at>, busy: boolean) => [...finalAnswers(rows, busy)]
  expect(green(run, false)).toEqual([1, 10])
  expect(green(run, true)).toEqual([1, 3]) // busy again: the one before stays
  expect(green(run.slice(0, 9), true)).toEqual([1, 3])
  // Mail that arrives while a tool runs doesn't make the text before that tool an answer.
  expect(green(at([['peer', 0], ['text', 5], ['tool', 6], ['peer', 300], ['text', 310]]), true)).toEqual([])
  // A keep-warm ping neither takes the green away nor gets it.
  const pinged = at([['peer', 0], ['text', 5], ['peer', 3000, '[agent-chat keepalive]'], ['text', 3003, 'ok']])
  expect(green(pinged.slice(0, 3), true)).toEqual([1])
  expect(green(pinged, false)).toEqual([1])
  // Your next message closes the run: its last answer keeps its green.
  expect(green([...run, ...at([['prompt', 0]]).map((r) => ({ ...r, pos: 11, ts: new Date(1.7e12 + 9e5).toISOString() }))], true)).toEqual([1, 10])
})

test('answers in a message are shown under their question, without ids', () => {
  const html = renderPromptText(
    `Go on.\n\nAnswer to "Which disk <b>…" (disk): WD.\n\nbut later\n\nNot needed: "Rename?" (rename)`,
    [{ id: 'disk', question: 'Which disk <b>should\nhold *it*?' }],
  )
  expect(html).toBe(
    'Go on.<div class="answers after"><div><span>Which disk &lt;b&gt;should hold it?</span><b>WD.\n\nbut later</b></div>' +
      '<div><span>Rename?</span><i>Not needed</i></div></div>',
  )
  expect(renderPromptText('Answer to "nothing" he said')).toBe('Answer to &quot;nothing&quot; he said')
})

test('sent files written as text, also inside a list, are unpacked', () => {
  expect(sentPaths(['/a b.html', '/c.png'])).toEqual(['/a b.html', '/c.png'])
  expect(sentPaths(['["/a.html", "/b.png"]'])).toEqual(['/a.html', '/b.png'])
  expect(sentPaths('["/a.html"]')).toEqual(['/a.html'])
  expect(sentPaths('/a.html')).toEqual(['/a.html'])
  expect(sentPaths(['["broken.html'])).toEqual(['["broken.html'])
  expect(sentPaths(undefined)).toEqual([])
})

test('an email address is something to copy, not a file or a link', () => {
  for (const render of [md, renderPromptText])
    for (const text of ['Write to ann.lee@example.com.', '(ann.lee@example.com)', 'Ann <ann.lee@example.com>, hi', 'mailto:ann.lee@example.com']) {
      const html = render(text)
      expect(html).toContain('data-mail="ann.lee@example.com"')
      expect(html).not.toContain('<a ')
    }
  expect(md('Ann <ann.lee@example.com>, hi')).toMatch(/&lt;<span[^>]*>ann.lee@example.com<\/span>&gt;, hi/)
  expect(md('`ann@example.com`')).toMatch(/<code><span class="mail"/)
  expect(md('[Ann](mailto:ann@example.com)')).toMatch(/data-mail="ann@example.com"[^>]*>Ann<\/span>/)
  expect(md('icon@2x.png and @scope/name and https://ann@example.com/x')).not.toContain('data-mail')
})
test('file:// links open the file on this Mac', () => {
  const named = md('[seven samples](file:///Users/demo/app/update-3/index.html). Next')
  expect(named).toContain('data-path="/Users/demo/app/update-3/index.html"')
  expect(named).toContain('>seven samples</a>. Next')
  expect(md('see file:///Users/demo/a%20b.html#top, please')).toContain('data-path="/Users/demo/a b.html"')
  expect(md('`file://localhost/Users/demo/a.html`')).toContain('data-path="/Users/demo/a.html"')
  expect(renderPromptText('file:///Users/demo/a.html')).toContain('data-path="/Users/demo/a.html"')
  // Another machine, and a path that tries to leave the attribute.
  expect(md('[x](file://server/share/a.html)')).not.toContain('data-path')
  expect(md('[x](file:///a/%22onclick=%22x.html)')).toContain('data-path="/a/&quot;onclick=&quot;x.html"')
})

test('card outcomes keep the message separate and escape comments', () => {
  const html = renderPromptText(`Start.\n\nDone: "Sign in" (db): <ready>\n\nChallenged your decision "Use SQL" (db): Why?`)
  expect(html).toContain('Start.<div class="answers after">')
  expect(html).toContain('<span>Sign in</span><b>Done: &lt;ready&gt;</b>')
  expect(html).toContain('<span>Use SQL</span><b>Challenged: Why?</b>')
})

test('report replies keep their title separate from a decision with the same id', () => {
  expect(renderPromptText('About your report "Ready." (build): <ship>', [
    { id: 'build', kind: 'decision', question: 'Ready. Use JSON.' },
    { id: 'build', kind: 'report', question: 'Ready. Tested.' },
  ])).toContain('<span>Ready. Tested.</span><b>Reply: &lt;ship&gt;</b>')
})

test('a command for the user gets a run button with exactly the text shown', () => {
  const html = md('Type here: `! ssh host cat "/etc/a b" | pbcopy`. It shows nothing')
  expect(html).toContain('<code>! ssh host cat &quot;/etc/a b&quot; | pbcopy</code>')
  expect(html).toContain('data-run="ssh host cat &quot;/etc/a b&quot; | pbcopy"')
  for (const plain of ['`TOKEN`', '`!important`', '`!= null`', '`!`', 'Stop! now', '```\n! ls\n```'])
    expect(md(plain)).not.toContain('data-run')
  expect(md('`! echo "><img src=x onerror=alert(1)>`')).not.toContain('<img')
})
