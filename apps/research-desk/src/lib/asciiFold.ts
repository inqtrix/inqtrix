/**
 * The one rule for short names built from titles (file names, export paths):
 * German umlauts and ß are written out (ä → ae, ö → oe, ü → ue, ß → ss),
 * then every other accent is dropped (NFKD without its combining marks).
 * Case stays; callers lower-case as they need. The server applies the same
 * rule (`src/inqtrix/artifact_names.py`), and the shared fixture
 * `tests/fixtures/artifact_name_parity.json` pins both through the canvas
 * file names.
 */

const WRITTEN_OUT: Readonly<Record<string, string>> = {
  ä: 'ae',
  ö: 'oe',
  ü: 'ue',
  ß: 'ss',
  Ä: 'Ae',
  Ö: 'Oe',
  Ü: 'Ue',
  ẞ: 'SS',
}

export function foldToAscii(value: string): string {
  return value
    .normalize('NFC')
    .replace(/[äöüßÄÖÜẞ]/g, (char) => WRITTEN_OUT[char] ?? char)
    .normalize('NFKD')
    .replace(/[̀-ͯ]/g, '')
}
