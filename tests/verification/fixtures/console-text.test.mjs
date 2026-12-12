import assert from 'node:assert/strict'
import test from 'node:test'

import { CONSOLE_LINE_LIMIT, consoleText } from './console-text.mjs'

test('a bearer credential and an authorization header lose their value', () => {
  assert.equal(consoleText('fetch failed: Bearer abc.DEF-123_x'), 'fetch failed: Bearer [redacted]')
  assert.equal(consoleText('Authorization: Basic dXNlcjpwYXNz'), 'Authorization: [redacted]')
  assert.equal(consoleText('{"authorization":"Bearer abc"}'), '{"authorization":"[redacted]"}')
})

test('cookies lose their value', () => {
  assert.equal(consoleText('Cookie: session=abc; theme=dark'), 'Cookie: [redacted]')
  assert.equal(consoleText('set-cookie: id=1; HttpOnly'), 'set-cookie: [redacted]')
})

test('credential parameters of a URL lose their value, other parameters stay', () => {
  assert.equal(
    consoleText('wss://host/collaboration?lease_token=a1&page=2&access_token=b2'),
    'wss://host/collaboration?lease_token=[redacted]&page=2&access_token=[redacted]',
  )
  assert.equal(
    consoleText('https://host/cb?code=c3&state=d4#id_token=e5'),
    'https://host/cb?code=[redacted]&state=[redacted]#id_token=[redacted]',
  )
  assert.equal(consoleText('https://host/a?token=f6'), 'https://host/a?token=[redacted]')
})

test('credential keys of JSON lose their value, other keys stay', () => {
  assert.equal(
    consoleText('{"lease_token":"abc","document_id":"doc-1","refresh_token": "x"}'),
    '{"lease_token":"[redacted]","document_id":"doc-1","refresh_token": "[redacted]"}',
  )
})

test('an ordinary error line stays as it is', () => {
  const line = 'Error: Minified React error #185; visit https://react.dev/errors/185 for the full message'
  assert.equal(consoleText(line), line)
})

test('a long line is cut at the limit and the cut is marked', () => {
  const text = 'x'.repeat(CONSOLE_LINE_LIMIT + 1)
  assert.equal(consoleText(text), `${'x'.repeat(CONSOLE_LINE_LIMIT)} [cut at ${CONSOLE_LINE_LIMIT} characters]`)
  assert.equal(consoleText('x'.repeat(CONSOLE_LINE_LIMIT)), 'x'.repeat(CONSOLE_LINE_LIMIT))
})
