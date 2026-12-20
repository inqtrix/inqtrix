import { Segmented } from '@/components/ui/segmented'
import { useLocale } from '@/i18n/LocaleProvider'
import { setStartMode, useStartMode, type StartMode } from './startMode'

/** The switch above the input of a new session: a conversation or a Deep
 * Research. */
export function StartSwitch({ available }: { available: boolean | undefined }) {
  const { t } = useLocale()
  const d = t.deepResearch
  const mode = useStartMode()
  if (!available) {
    return (
      <div className="flex flex-col items-center gap-1 pb-2 t-meta text-muted-foreground" role="status">
        {available === false && <span>{d.requiresThorough}</span>}
        {mode === 'research' && (
          <button type="button" className="underline" onClick={() => setStartMode('conversation')}>
            {d.startConversation}
          </button>
        )}
      </div>
    )
  }
  const options = [
    { label: d.startConversation, value: 'conversation' as const },
    { label: t.navigation.deepResearch, value: 'research' as const },
  ]
  return (
    <div className="flex justify-center pb-2" data-research-start-switch>
      <Segmented<StartMode> label={d.startKind} onChange={setStartMode} options={options} value={mode} />
    </div>
  )
}
