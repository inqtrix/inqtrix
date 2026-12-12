import { useSyncExternalStore } from 'react'

import type { TemplateKind } from '@/features/promptLibrary/templates'
import type { RequestedPlace } from './frame/places'

/**
 * What a place of the library is asked to show when it opens next: a thing
 * in its sheet, a sheet to begin something new, or files to take in. Every
 * part of the app may ask (the search does); the place takes the request
 * once it shows, and only one taker gets it, also where React runs an effect
 * twice. A request is no state of the place: what the place then shows is
 * its own.
 */
export type PlaceRequest =
  | { kind: 'file'; id: string }
  | { kind: 'index'; id: string }
  /** A collection of the server, as the knowledge shows it beside the indexes. */
  | { kind: 'server-collection'; id: string }
  | { kind: 'create-index' }
  | { files: readonly File[]; kind: 'upload' }
  | { key: string; kind: 'template' }
  | { kind: 'new-template'; type: TemplateKind }

const pending = new Map<RequestedPlace, PlaceRequest>()
const listeners = new Set<() => void>()

function notify() {
  for (const listener of listeners) listener()
}

/** Asks a place to show something when it opens next; a later request to
 * the same place replaces an earlier one. */
export function requestPlace(place: RequestedPlace, request: PlaceRequest): void {
  pending.set(place, request)
  notify()
}

/** Takes the request for the place: true for the one taker that gets it,
 * false where it is gone already or another came meanwhile. */
export function takePlaceRequest(place: RequestedPlace, request: PlaceRequest): boolean {
  if (pending.get(place) !== request) return false
  pending.delete(place)
  notify()
  return true
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** The request waiting for a place, if any. */
export function usePlaceRequest(place: RequestedPlace): PlaceRequest | null {
  return useSyncExternalStore(subscribe, () => pending.get(place) ?? null, () => null)
}
