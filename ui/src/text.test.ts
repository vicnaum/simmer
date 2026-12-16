import { droppedPaths } from './text'
import { expect, test } from 'vitest'
import { md, renderPromptText } from './text'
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
  expect([...finalAnswers(rows, false)]).toEqual([1])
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
  expect([...finalAnswers(rows, false)]).toEqual([1, 3])
  expect([...finalAnswers(rows.slice(0, 4), true)]).toEqual([1])
})
