/** Files a choice left behind because the server takes none so large. */
export type RefusedUpload = { limitBytes: number; names: string[] }

/** A choice of files split by the server's upload limit: those it takes, and
 * the names of those it refuses for their size, which never start on their
 * way. Without a published limit every file fits. */
export function splitByUploadLimit(
  files: readonly File[],
  limitBytes: number | null | undefined,
): { fitting: File[]; refused: RefusedUpload | null } {
  if (!limitBytes || limitBytes <= 0) return { fitting: [...files], refused: null }
  const fitting = files.filter((file) => file.size <= limitBytes)
  const names = files.filter((file) => file.size > limitBytes).map((file) => file.name)
  return { fitting, refused: names.length > 0 ? { limitBytes, names } : null }
}
