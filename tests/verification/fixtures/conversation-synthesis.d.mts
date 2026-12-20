import type { Locator } from '@playwright/test'

export function verifyPublishedAnswer(turn: Locator, text: string | RegExp, message: string): Promise<void>
export function verifySynthesis(synthesis: Locator, name: string): Promise<void>
