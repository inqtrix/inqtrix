import { clsx, type ClassValue } from 'clsx'
import { extendTailwindMerge } from 'tailwind-merge'

/** tailwind-merge keeps the later of two classes of one kind. It has to know
 * the names the stylesheet's theme adds to a kind (`h-control-sm`,
 * `shadow-float`, `rounded-card`), or both stay and the order of the
 * stylesheet decides. A test holds this list to the theme. */
const twMerge = extendTailwindMerge({
  extend: {
    theme: {
      radius: ['card', 'window', 'pill'],
      shadow: ['card', 'thumb', 'window', 'float'],
      spacing: ['control-sm', 'control', 'control-lg'],
    },
  },
})

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}
