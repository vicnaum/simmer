import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test } from 'vitest'
import { Todos } from './Activity'

test('shows open tasks, current one marked, finished ones folded', () => {
  const html = renderToStaticMarkup(
    <Todos
      todos={[
        { id: '1', subject: 'Verify references', activeForm: 'Checking references', status: 'in_progress' },
        { id: '2', subject: 'List the models', status: 'completed' },
        { id: '3', subject: 'Write the supplement', status: 'pending' },
      ]}
    />,
  )
  expect(html).toContain('todo-row in_progress')
  expect(html).toContain('Write the supplement')
  expect(html).not.toContain('List the models')
  expect(html).toContain('+1 done')
})

test('nothing when every task is done', () => {
  expect(renderToStaticMarkup(<Todos todos={[{ id: '1', subject: 'x', status: 'completed' }]} />)).toBe('')
})
