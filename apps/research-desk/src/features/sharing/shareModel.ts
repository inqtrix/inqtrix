/** Pure sharing logic — kept free of React so vitest covers it directly. */

import type {
  SharePermissionValue,
  UserSearchResult,
} from './types'
import { translations } from '@/i18n/translations'

const VIEW_EDIT_PERMISSIONS = ['view', 'edit'] as const
const EDITOR_DOCUMENT_PERMISSIONS = ['view', 'suggest', 'edit'] as const

/** Grantable permissions mirror the server's resource-specific policy. */
export function sharePermissionsForResource(
  resourceType: string,
): readonly SharePermissionValue[] {
  return resourceType === 'editor_document'
    ? EDITOR_DOCUMENT_PERMISSIONS
    : VIEW_EDIT_PERMISSIONS
}

/** Exhaustive label selection shared by the dialog and inbox panel. */
export function sharePermissionLabel(
  permission: SharePermissionValue,
  locale: 'de' | 'en',
  labels: { edit: string; view: string },
): string {
  return permission === 'suggest'
    ? translations[locale].shareDialog.suggest
    : labels[permission]
}

/** Toggle a user in the dialog's invitee selection (dedup by canonical id). */
export function toggleSelectedUser(
  selected: readonly UserSearchResult[],
  user: UserSearchResult,
): UserSearchResult[] {
  if (selected.some((entry) => entry.id === user.id)) {
    return selected.filter((entry) => entry.id !== user.id)
  }
  return [...selected, user]
}

/** Typeahead rows minus everyone who already holds a share or is picked. */
export function selectableSearchResults(
  results: readonly UserSearchResult[],
  existingUserIds: ReadonlySet<string>,
): UserSearchResult[] {
  return results.filter((user) => !existingUserIds.has(user.id))
}

/** Visible label for one person (display name first, email fallback). */
export function personLabel(
  displayName: string | null | undefined,
  email: string | null | undefined,
  fallback: string,
): string {
  return displayName?.trim() || email?.trim() || fallback
}
