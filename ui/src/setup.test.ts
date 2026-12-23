import { expect, test } from 'vitest'
import { shellPath } from './format'

test('the login command keeps a folder with spaces or quotes as one word', () => {
  expect(shellPath('/home/me/.claude-work')).toBe('/home/me/.claude-work')
  expect(shellPath('~/my work')).toBe("~/'my work'")
  expect(shellPath("/tmp/it's here")).toBe("'/tmp/it'\\''s here'")
})
