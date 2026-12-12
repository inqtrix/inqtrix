/**
 * The uploads a person has not been asked about yet, kept for as long as the
 * app is open. An upload goes on while a person is elsewhere in the app; the
 * page of the files offers what it brought to the knowledge when they come
 * back. Kept by the scope the files belong to, so that another project or
 * another person starts without them.
 */
const awaiting = new Map<string, readonly string[]>()
const NONE: readonly string[] = []

/** The uploaded files of a scope that wait for the offer, in the order they came. */
export function uploadsAwaitingOffer(scope: string): readonly string[] {
  return awaiting.get(scope) ?? NONE
}

/** Keeps the files that wait for the offer; none clears the scope. */
export function keepUploadsAwaitingOffer(scope: string, fileIds: readonly string[]): void {
  if (fileIds.length === 0) awaiting.delete(scope)
  else awaiting.set(scope, fileIds)
}
