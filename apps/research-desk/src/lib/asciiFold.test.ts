import { describe, expect, it } from 'vitest'

import { foldToAscii } from './asciiFold'

describe('foldToAscii', () => {
  it('writes German umlauts and ß out instead of dropping their dots', () => {
    expect(foldToAscii('Öffentliche Übersicht über Ähnliches')).toBe('Oeffentliche Uebersicht ueber Aehnliches')
    expect(foldToAscii('Straße und Maß')).toBe('Strasse und Mass')
    expect(foldToAscii('GROẞE')).toBe('GROSSE')
  })

  it('treats a decomposed umlaut like a composed one', () => {
    expect(foldToAscii('Müller')).toBe('Mueller')
  })

  it('drops every other accent', () => {
    expect(foldToAscii('Café à la crème, Résumé')).toBe('Cafe a la creme, Resume')
  })

  it('leaves plain text and other scripts as they are', () => {
    expect(foldToAscii('Zahlen 123 und Q&A')).toBe('Zahlen 123 und Q&A')
    expect(foldToAscii('日本語')).toBe('日本語')
  })
})
