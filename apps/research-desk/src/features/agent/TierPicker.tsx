import { Fragment } from 'react'

import { Gauge, Layers, LockKeyhole, MessageSquareText, Search, SlidersHorizontal, Sparkles } from '@/components/icons'
import { DropdownMenuItem, DropdownMenuSeparator } from '@/components/ui/dropdown-menu'
import { OptionMenuItem } from '@/components/ui/option-menu'
import type { AgentTierCapability, TierId } from '@/features/researchRuns'
import { useLocale } from '@/i18n/LocaleProvider'
import { effortLevelLabel } from '@/lib/modelCard'
import { tierLabel } from './runSetupLabels'

const icons = {
  schnell: Gauge,
  standard: SlidersHorizontal,
  gruendlich: Search,
  tief: Layers,
  ultra: Sparkles,
}

export function TierPicker({ tiers, selected, onChange }: {
  tiers: AgentTierCapability[]
  selected: TierId | null
  onChange: (tier: TierId) => void
}) {
  const { t } = useLocale()
  const labels = t.agent.composer
  const hints = {
    schnell: labels.tierSchnellHint,
    standard: labels.tierStandardHint,
    gruendlich: labels.tierGruendlichHint,
    tief: labels.tierTiefHint,
    ultra: labels.tierUltraHint,
  }
  return [...tiers].reverse().map(({ id, available, reason_code, default_effort }) => {
    if (id === 'direkt') {
      return (
        <Fragment key={id}>
          <DropdownMenuSeparator className="mx-0 mt-1 mb-0" />
          <DropdownMenuItem
            disabled={!available}
            className="gap-2.5 rounded-none bg-brand/5 px-2.5 py-2 data-[disabled]:opacity-100"
            onSelect={() => onChange(id)}
          >
            <MessageSquareText className="text-brand" />
            <span className="t-list text-brand">{labels.tierDirect}</span>
            <span data-option-description className="min-w-0 flex-1 t-meta-sm text-muted-foreground">
              {available ? labels.tierDirectHint : labels.tierDirectDisabled}
            </span>
            {!available && <LockKeyhole className="text-muted-foreground" />}
          </DropdownMenuItem>
        </Fragment>
      )
    }
    const effort = available && default_effort
      ? labels.tierThinking.replace('{level}', () => effortLevelLabel(default_effort, t.agent.timeline.effortLevels))
      : ''
    return (
      <OptionMenuItem
        key={id}
        active={selected === id}
        description={reason_code === 'operator_disabled' ? labels.tierDisabled : hints[id]}
        disabled={!available}
        icon={icons[id]}
        label={[tierLabel(id, t), effort].filter(Boolean).join(' · ')}
        onSelect={() => onChange(id)}
        wrapDescription
      />
    )
  })
}
