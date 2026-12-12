/**
 * Filling the `{name}` slots of a text. The names are read from the text's
 * literal type, so a slot that is not filled, or a name the text does not
 * have, does not compile. A text whose type is a plain `string` (built at
 * run time) takes any names.
 */

/** The slot names of a text: every `{name}`; a `{{name}}` is no slot. */
export type Placeholders<T extends string> = T extends `${string}{${infer Name}}${infer Rest}`
  ? (Name extends `${string}{${string}` ? never : Name) | Placeholders<Rest>
  : never

type Value = string | number

type Values<T extends string> = string extends T ? Record<string, Value> : Record<Placeholders<T>, Value>

/** `text` with every `{name}` slot filled from `values`. A value is put in as
 * it is: a `$` in it means nothing, unlike in a string given to `replace`. */
export function fill<T extends string>(text: T, values: Values<T>): string {
  const given = values as Record<string, Value>
  return text.replace(/\{([A-Za-z_]+)\}/g, (slot, name: string) => (name in given ? String(given[name]) : slot))
}
