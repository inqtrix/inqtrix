/**
 * The words of the audit trail: what an action says to a person.
 *
 * The server names an action as a thing and what happened to it, joined by a
 * dot (`run.completed`, `knowledge_document.reindexed`). The words follow
 * that: one for the thing, one for what happened, and a sentence of its own
 * for the names that do not read that way.
 */
export type AuditWords = {
  /** What happened, as the last part of an action names it. */
  events: Record<string, string>
  /** The thing, as everything before the last dot names it. */
  things: Record<string, string>
  /** Actions that have words of their own. */
  whole: Record<string, string>
}

/**
 * An action in words, or `null` where the words do not know it: a new
 * action of a newer server then shows as the server writes it, instead of
 * as a guess.
 */
export function auditActionWords(action: string, words: AuditWords): string | null {
  const whole = words.whole[action]
  if (whole) return whole
  const cut = action.lastIndexOf('.')
  if (cut <= 0) return null
  const thing = words.things[action.slice(0, cut)]
  const event = words.events[action.slice(cut + 1)]
  return thing && event ? `${thing} ${event}` : null
}
