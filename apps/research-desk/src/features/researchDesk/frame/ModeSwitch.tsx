import type { CSSProperties } from 'react'

import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { useLocale } from '@/i18n/LocaleProvider'
import { PLACE_BY_VIEW, SURFACES, type FrameMode } from './places'

/**
 * The switch between the two working surfaces, Agent Desk and Editor: a light
 * track with a thumb that slides to the chosen side (`components/ui/segmented.css`,
 * .inqtrix-segmented). The thumb stays on the surface while Resources or
 * Templates are open; a press returns to it.
 */
export function ModeSwitch({ mode, onSelect }: { mode: FrameMode; onSelect: (mode: FrameMode) => void }) {
  const { t } = useLocale()
  const style = { '--segment-count': SURFACES.length, '--segment-index': SURFACES.indexOf(mode) } as CSSProperties

  return (
    <div aria-label={t.frame.mode} className="inqtrix-segmented" role="group" style={style}>
      {SURFACES.map((item) => {
        const Icon = PLACE_BY_VIEW[item].icon
        const label = PLACE_BY_VIEW[item].label(t)
        return (
          <Tooltip key={item}>
            <TooltipTrigger asChild>
              <button
                aria-label={label}
                aria-pressed={mode === item}
                className="inqtrix-segmented-item"
                onClick={() => onSelect(item)}
                type="button"
              >
                <Icon aria-hidden className="icon-md" />
              </button>
            </TooltipTrigger>
            <TooltipContent>{label}</TooltipContent>
          </Tooltip>
        )
      })}
    </div>
  )
}
