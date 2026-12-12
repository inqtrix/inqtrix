import { useId, type KeyboardEvent, type ReactNode } from 'react'

import { Segmented, type SegmentedOption } from '@/components/ui/segmented'
import { Switch } from '@/components/ui/switch'
import { useLocale } from '@/i18n/LocaleProvider'
import type { TranslationDictionary } from '@/i18n/translations'
import { cn } from '@/lib/utils'
import {
  useTheme,
  type ThemeMode,
  type ThemePreset,
  type UserBubbleTone,
} from '@/theme/ThemeProvider'
import { THEME_MODE_ICONS, THEME_MODES, THEME_PRESETS, USER_BUBBLE_TONES } from '@/theme/themes'

import { SettingsRow, SettingsSection } from '@/components/ui/settings-list'

const PRESETS: ReadonlyArray<{ label: (t: TranslationDictionary) => string; value: ThemePreset }> = THEME_PRESETS
  .map((value) => ({ label: (t: TranslationDictionary) => t.settings[value], value }))

const BUBBLE_TONE_LABELS: Record<UserBubbleTone, (t: TranslationDictionary) => string> = {
  gray: (t) => t.settings.userBubbleGray,
  ink: (t) => t.settings.userBubbleInk,
  mint: (t) => t.settings.userBubbleMint,
  orange: (t) => t.settings.userBubbleOrange,
  sky: (t) => t.settings.userBubbleSky,
  violet: (t) => t.settings.userBubbleViolet,
}

const BUBBLE_TONES: ReadonlyArray<{ label: (t: TranslationDictionary) => string; value: UserBubbleTone }> = USER_BUBBLE_TONES
  .map((value) => ({ label: BUBBLE_TONE_LABELS[value], value }))

/** Light or dark, the colour theme, the colour of one's own messages and
 * high contrast. The stylesheet holds every colour shown here. */
export function AppearanceSection() {
  const { t } = useLocale()
  const {
    contrastMode,
    preset,
    setContrastMode,
    setPreset,
    setTheme,
    setUserBubbleTone,
    theme,
    userBubbleTone,
  } = useTheme()
  const contrastId = useId()
  const modes: ReadonlyArray<SegmentedOption<ThemeMode>> = THEME_MODES
    .map((value) => ({ icon: THEME_MODE_ICONS[value], label: t.common[value], value }))

  return (
    <SettingsSection>
      <SettingsRow description={t.settings.modeDescription} title={t.common.theme}>
        <Segmented label={t.common.theme} onChange={setTheme} options={modes} value={theme} />
      </SettingsRow>
      <SettingsRow description={t.settings.themeDescription} title={t.settings.theme}>
        <Swatches
          label={t.settings.theme}
          onChange={setPreset}
          options={PRESETS.map((option) => ({
            label: option.label(t),
            swatch: <span className="inqtrix-theme-swatch block size-full rounded-full" data-theme-preset={option.value} />,
            value: option.value,
          }))}
          value={preset}
        />
      </SettingsRow>
      <SettingsRow description={t.settings.userBubbleToneDescription} title={t.settings.userBubbleTone}>
        <Swatches
          label={t.settings.userBubbleTone}
          onChange={setUserBubbleTone}
          options={BUBBLE_TONES.map((option) => ({
            label: option.label(t),
            swatch: (
              <span className="inqtrix-user-bubble-tone-preview block size-full" data-user-bubble-tone={option.value}>
                <span className="inqtrix-user-bubble block size-full rounded-full border" />
              </span>
            ),
            value: option.value,
          }))}
          value={userBubbleTone}
        />
      </SettingsRow>
      <SettingsRow description={t.settings.highContrastDescription} descriptionId={contrastId} title={t.settings.highContrast}>
        <Switch
          aria-describedby={contrastId}
          aria-label={t.settings.highContrast}
          checked={contrastMode === 'high'}
          onCheckedChange={(checked) => setContrastMode(checked ? 'high' : 'standard')}
        />
      </SettingsRow>
    </SettingsSection>
  )
}

/** A choice among colours: one round swatch each, the chosen one ringed and
 * named beside them. Left and right choose the neighbouring colour. */
function Swatches<T extends string>({
  label,
  onChange,
  options,
  value,
}: {
  label: string
  onChange: (value: T) => void
  options: ReadonlyArray<{ label: string; swatch: ReactNode; value: T }>
  value: T
}) {
  const chosen = Math.max(0, options.findIndex((option) => option.value === value))

  const move = (event: KeyboardEvent<HTMLButtonElement>) => {
    const step = event.key === 'ArrowRight' || event.key === 'ArrowDown'
      ? 1
      : event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 0
    const next = options[chosen + step]
    if (step === 0 || !next) return
    event.preventDefault()
    onChange(next.value)
    event.currentTarget.parentElement?.querySelectorAll<HTMLElement>('[role="radio"]')[chosen + step]?.focus()
  }

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 sm:justify-end">
      <span aria-hidden className="t-meta text-muted-foreground" data-swatch-name>{options[chosen]?.label}</span>
      <div aria-label={label} className="flex items-center gap-2" data-swatches role="radiogroup">
        {options.map((option, index) => (
          <button
            aria-checked={index === chosen}
            aria-label={option.label}
            className={cn(
              'size-control-sm shrink-0 rounded-full p-0.5 ring-offset-2 ring-offset-card',
              '[transition:scale_var(--motion-control)] hover:scale-105',
              'inqtrix-focus',
              index === chosen && 'ring-2 ring-foreground',
            )}
            key={option.value}
            onClick={() => onChange(option.value)}
            onKeyDown={move}
            role="radio"
            tabIndex={index === chosen ? 0 : -1}
            title={option.label}
            type="button"
          >
            {option.swatch}
          </button>
        ))}
      </div>
    </div>
  )
}
