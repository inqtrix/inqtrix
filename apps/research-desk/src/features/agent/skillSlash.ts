/**
 * `/`-menu detection for the agent composer — the
 * slash twin of `detectCollectionMention` (same adapter pattern; the
 * shared composer mention module stays untouched). A slash token only
 * counts at the start of the text or after whitespace, so paths and
 * URLs never open the menu.
 */

export type SkillSlashState = {
  /** Char index of the `/` in the textarea value. */
  start: number
  query: string
}

export function detectSkillSlash(
  value: string,
  caret: number,
): SkillSlashState | null {
  const safeCaret = Math.max(0, Math.min(caret, value.length))
  const beforeCaret = value.slice(0, safeCaret)
  const match = /(?:^|\s)\/([a-z0-9-]*)$/i.exec(beforeCaret)
  if (!match) return null
  return {
    query: match[1].toLowerCase(),
    start: safeCaret - match[1].length - 1,
  }
}

/** Source and format commands can also be the last word of the request.
 * Delivery actions always require a separate, explicit selection. */
export const COMPOSER_COMMAND_OPTIONS = [
  { id: 'web', token: 'web' },
  { id: 'knowledge', token: 'knowledge' },
  { id: 'canvas', token: 'canvas' },
  { id: 'chat', token: 'chat' },
] as const

export type ComposerCommandId = (typeof COMPOSER_COMMAND_OPTIONS)[number]['id']
