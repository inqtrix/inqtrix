import {
  forwardRef,
  type ForwardRefExoticComponent,
  type RefAttributes,
  type SVGProps,
} from 'react'
import type { Icon as GlyphComponent } from '@phosphor-icons/react'

/**
 * The weights the app draws. `bold` is the weight of an icon in its three
 * tiers of 12, 14 and 16 px: its line is then about as strong as the stem of
 * the text beside it, so a muted icon keeps its presence. `regular` is for
 * an icon from 20 px, `fill` marks the chosen state, and `duotone` is for
 * icons from 24 px in tiles and empty states. `fill` suits a glyph with an
 * area of its own: the icon set draws a glyph made of lines only (a check,
 * an arrow, a letter) knocked out of a filled square.
 */
export type IconWeight = 'regular' | 'fill' | 'bold' | 'duotone'

/**
 * What an icon takes. The glyphs are filled shapes: their colour is the text
 * colour, and the filled state is a weight, so colour, fill and stroke
 * attributes are no part of it.
 */
export type IconProps = Omit<
  SVGProps<SVGSVGElement>,
  'color' | 'fill' | 'ref' | 'stroke' | 'strokeWidth'
> & {
  size?: number | string
  weight?: IconWeight
}

/** The component type of every icon of this module. */
export type LucideIcon = ForwardRefExoticComponent<
  IconProps & RefAttributes<SVGSVGElement>
>

type IconOptions = {
  /** Draws the glyph flipped left to right. */
  mirrored?: boolean
  /** The weight of a glyph that is too faint in regular, at every size. */
  weight?: IconWeight
}

/**
 * Flips a glyph in the stylesheet. The `transform` attribute the icon package
 * sets for this has no effect on an outermost `svg` in WebKit.
 */
const MIRRORED_CLASS = '-scale-x-100'

const DEFAULT_SIZE = 24

/** From this size in px an icon draws regular unless its caller names a weight. */
const REGULAR_FROM_PX = 20

/**
 * The size utilities that state 20 px or more (`size-5`, `h-6`, `size-10`).
 * An icon that states nothing is one of the tiers `icon-xs`, `icon-sm` and
 * `icon-md` or takes 16 px from the button or the menu entry around it.
 */
const LARGE_SIZE_CLASS = /(?:^|\s)(?:size|h)-(?:[5-9]|\d{2,})(?:\.5)?(?=\s|$)/

const NAMING_PROPS = ['aria-label', 'aria-labelledby', 'title'] as const

/**
 * Binds a glyph to the rules every icon of the app follows: its name as
 * `data-icon`, 24 px unless a size or a size class says otherwise, the weight
 * by size, and hidden from assistive technology unless it carries a name.
 */
export function defineIcon(
  name: string,
  Glyph: GlyphComponent,
  { mirrored = false, weight: glyphWeight }: IconOptions = {},
): LucideIcon {
  const Icon = forwardRef<SVGSVGElement, IconProps>(
    ({ className, size, weight, ...props }, ref) => {
      const propsByName = props as Record<string, unknown>
      const isNamed = props.children != null
        || NAMING_PROPS.some((prop) => propsByName[prop] != null)

      return (
        <Glyph
          ref={ref}
          className={mirrored ? [MIRRORED_CLASS, className].filter(Boolean).join(' ') : className}
          data-icon={name}
          size={size ?? DEFAULT_SIZE}
          weight={weight ?? glyphWeight ?? weightForSize(className, size)}
          {...(isNamed ? {} : { 'aria-hidden': true })}
          {...props}
        />
      )
    },
  )

  Icon.displayName = name
  return Icon
}

/** Bold in the three tiers, regular once the icon states 20 px or more. */
function weightForSize(className: string | undefined, size: number | string | undefined): IconWeight {
  if (typeof size === 'number') return size < REGULAR_FROM_PX ? 'bold' : 'regular'
  if (className && LARGE_SIZE_CLASS.test(className)) return 'regular'
  return 'bold'
}
