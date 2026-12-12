/** Longest console line a report of the browser scenarios keeps; a component
 * stack of the built app fits. */
export const CONSOLE_LINE_LIMIT = 20_000

// Credentials as a browser prints them: in a header, a cookie, a query
// parameter or a JSON key. Each keeps its name and loses its value.
const REDACTIONS = [
  [/\b(authorization)(\s*[:=]\s*"?)[^"\n]+/gi, '$1$2[redacted]'],
  [/\bBearer\s+[A-Za-z0-9._~+/=-]+/g, 'Bearer [redacted]'],
  [/\b(set-cookie|cookie)(\s*[:=]\s*)[^\n]+/gi, '$1$2[redacted]'],
  [/([?&#][A-Za-z0-9_.-]*(?:token|secret|password|code|state)=)[^&\s"'#]+/gi, '$1[redacted]'],
  [/("[A-Za-z0-9_.-]*(?:token|secret|password|cookie|authorization)"\s*:\s*")[^"]*(")/gi, '$1[redacted]$2'],
]

/** One console line for the report: credentials replaced, at most
 * CONSOLE_LINE_LIMIT characters, the end marked. */
export function consoleText(text) {
  let redacted = text
  for (const [pattern, replacement] of REDACTIONS) redacted = redacted.replace(pattern, replacement)
  return redacted.length > CONSOLE_LINE_LIMIT
    ? `${redacted.slice(0, CONSOLE_LINE_LIMIT)} [cut at ${CONSOLE_LINE_LIMIT} characters]`
    : redacted
}
