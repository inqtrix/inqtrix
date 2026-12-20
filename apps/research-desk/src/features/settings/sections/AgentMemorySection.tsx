import { useEffect, useId, useState, type ReactNode } from 'react'

import type { AgentMemoryWire } from '@/api/inqtrixClient'
import { Check, Save, Search, ThumbsDown, ThumbsUp, Trash2, X } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea'
import {
  agentMemoryModeLabel,
  pendingAgentMemoryCandidates,
  visibleAgentFeedback,
} from '@/features/agent/memoryModel'
import { useAgentMemory, type AgentMemoryHandle } from '@/features/agent/useAgentMemory'
import { useDemoAgentMemory } from '@/features/agent'
import { useLocale } from '@/i18n/LocaleProvider'
import { formatMessageTimestamp } from '@/lib/time'
import { useTheme } from '@/theme/ThemeProvider'

import { State } from '@/components/ui/state'
import { SettingsRow, SettingsSection, States } from '@/components/ui/settings-list'
import type { SettingsContext } from '../settingsSections'

/** The search asks the server once the person has paused, not on every key. */
const SEARCH_PAUSE_MS = 250

/** What the agent keeps about the person: whether it may, what it proposes,
 * what is stored, and the person's ratings of its runs. */
export function AgentMemorySection({ settings }: { settings: SettingsContext }) {
  return settings.isDemoMode ? <DemoMemory /> : <AccountMemory settings={settings} />
}

function DemoMemory() {
  const [enabled, setEnabled] = useState(false)
  const { locale } = useLocale()
  const memory = useDemoAgentMemory(locale)
  return <MemoryPanel memory={memory} enabled={enabled} onEnabledChange={setEnabled} />
}

function AccountMemory({ settings }: { settings: SettingsContext }) {
  const { agentMemoryEnabled, setAgentMemoryEnabled } = useTheme()
  const memory = useAgentMemory({
    apiKey: settings.apiKey,
    baseUrl: import.meta.env.VITE_INQTRIX_API_BASE_URL || undefined,
  })
  return <MemoryPanel memory={memory} enabled={agentMemoryEnabled} onEnabledChange={setAgentMemoryEnabled} />
}

function MemoryPanel({ memory, enabled, onEnabledChange }: {
  memory: Omit<AgentMemoryHandle, 'refresh'>
  enabled: boolean
  onEnabledChange: (value: boolean) => void
}) {
  const { locale, t } = useLocale()
  const [drafts, setDrafts] = useState<Record<string, AgentMemoryWire>>({})
  const [busyId, setBusyId] = useState<string | null>(null)
  const [query, setQuery] = useState(memory.searchQuery)
  // What waits for a yes before it is deleted: one memory, or all of them.
  const [deleting, setDeleting] = useState<AgentMemoryWire | 'all' | null>(null)
  const enableId = useId()

  useEffect(() => {
    setDrafts(Object.fromEntries(memory.memories.map((item) => [item.id, { ...item }])))
  }, [memory.memories])

  const { searchQuery, setSearchQuery } = memory
  useEffect(() => {
    if (query === searchQuery) return undefined
    const timer = window.setTimeout(() => setSearchQuery(query), SEARCH_PAUSE_MS)
    return () => window.clearTimeout(timer)
  }, [query, searchQuery, setSearchQuery])

  const status = memory.status
  const unavailable = !status || !status.available
  const candidates = pendingAgentMemoryCandidates(memory.candidates)
  const feedback = visibleAgentFeedback(memory.feedback)

  async function run(id: string, action: () => Promise<void>) {
    setBusyId(id)
    try {
      await action()
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="flex flex-col gap-6">
      <SettingsSection>
        <SettingsRow description={t.agentMemory.enableDescription} descriptionId={enableId} title={t.agentMemory.enableTitle}>
          <Switch
            aria-describedby={enableId}
            aria-label={t.agentMemory.enableTitle}
            checked={enabled}
            onCheckedChange={onEnabledChange}
          />
        </SettingsRow>
        <SettingsRow
          description={status?.principal_eligible === false ? t.agentMemory.authRequired : t.agentMemory.statusHelper}
          title={t.agentMemory.statusTitle}
        >
          <States>
            <State data-memory-state="service" tone={unavailable ? 'attention' : 'done'}>
              {unavailable ? t.agentMemory.unavailable : t.agentMemory.available}
            </State>
            {unavailable ? null : (
              <span className="t-list-regular text-muted-foreground" data-memory-mode>{agentMemoryModeLabel(status)}</span>
            )}
            {status?.degraded_reason ? <State data-memory-state="degraded" tone="attention">{t.agentMemory.degraded}</State> : null}
          </States>
        </SettingsRow>
        {memory.error ? (
          <p className="py-3 t-meta text-destructive" role="alert">{memory.error}</p>
        ) : null}
      </SettingsSection>

      <SettingsSection description={t.agentMemory.candidatesDescription} title={t.agentMemory.candidatesTitle}>
        {candidates.length === 0 ? (
          <Nothing>{t.agentMemory.noCandidates}. {t.agentMemory.noCandidatesDescription}</Nothing>
        ) : candidates.map((candidate) => (
          <div className="flex flex-col gap-2 py-3 sm:flex-row sm:items-start sm:gap-4" key={candidate.id}>
            <div className="min-w-0 sm:flex-1">
              <p className="t-list text-foreground">{candidate.content}</p>
              <p className="mt-0.5 t-meta text-muted-foreground">
                {candidate.scope} · {candidate.category} · {candidate.reason}
              </p>
            </div>
            <div className="flex shrink-0 gap-1.5">
              <Button
                disabled={busyId === candidate.id || unavailable}
                onClick={() => run(candidate.id, () => memory.acceptCandidate(candidate.id))}
                size="sm"
              >
                <Check />
                {t.agentMemory.accept}
              </Button>
              <Button
                disabled={busyId === candidate.id}
                onClick={() => run(candidate.id, () => memory.rejectCandidate(candidate.id))}
                size="sm"
                variant="outline"
              >
                <X />
                {t.agentMemory.reject}
              </Button>
            </div>
          </div>
        ))}
      </SettingsSection>

      <SettingsSection description={t.agentMemory.memoriesDescription} title={t.agentMemory.memoriesTitle}>
        <div className="relative py-3">
          <Search aria-hidden className="pointer-events-none absolute left-2.5 top-1/2 icon-sm -translate-y-1/2 text-muted-foreground" />
          <Input
            aria-label={t.agentMemory.searchTitle}
            className="px-8"
            disabled={unavailable}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t.agentMemory.searchPlaceholder}
            role="searchbox"
            value={query}
          />
          {query ? (
            <Button
              aria-label={t.common.clearSearch}
              className="absolute right-0.5 top-1/2 -translate-y-1/2"
              onClick={() => setQuery('')}
              size="icon"
              variant="ghost"
            >
              <X />
            </Button>
          ) : null}
        </div>
        {memory.memories.length === 0 ? (
          <Nothing>{t.agentMemory.noMemories}. {t.agentMemory.noMemoriesDescription}</Nothing>
        ) : memory.memories.map((item) => {
          const draft = drafts[item.id] ?? item
          const rateable = busyId !== item.id && !unavailable && Boolean(item.source_run_id)
          return (
            <div className="flex flex-col gap-2 py-3" key={item.id}>
              <div className="flex min-w-0 items-center justify-between gap-3">
                <div className="min-w-0">
                  <p className="t-list text-foreground">{draft.scope} · {draft.category}</p>
                  <p className="mt-0.5 truncate t-mono text-muted-foreground">{item.id}</p>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <Button
                    aria-label={t.agentMemory.feedbackGivePositive}
                    disabled={!rateable}
                    onClick={() => run(item.id, () => memory.submitFeedback(item, 'positive'))}
                    size="icon"
                    title={t.agentMemory.feedbackGivePositive}
                    variant="ghost"
                  >
                    <ThumbsUp />
                  </Button>
                  <Button
                    aria-label={t.agentMemory.feedbackGiveNegative}
                    disabled={!rateable}
                    onClick={() => run(item.id, () => memory.submitFeedback(item, 'negative'))}
                    size="icon"
                    title={t.agentMemory.feedbackGiveNegative}
                    variant="ghost"
                  >
                    <ThumbsDown />
                  </Button>
                  <Button
                    disabled={busyId === item.id || unavailable}
                    onClick={() => run(item.id, () => memory.updateMemory(draft))}
                    size="sm"
                    variant="outline"
                  >
                    <Save />
                    {t.common.save}
                  </Button>
                  <Button disabled={busyId === item.id} onClick={() => setDeleting(item)} size="sm" variant="outline">
                    <Trash2 />
                    {t.common.delete}
                  </Button>
                </div>
              </div>
              <Textarea
                aria-label={t.agentMemory.memoryContent}
                onChange={(event) => setDrafts((current) => ({
                  ...current,
                  [item.id]: { ...draft, content: event.target.value },
                }))}
                value={draft.content}
              />
            </div>
          )
        })}
        <SettingsRow description={t.agentMemory.clearDescription} title={t.agentMemory.clearTitle}>
          <Button
            disabled={memory.memories.length === 0 || busyId === 'clear'}
            onClick={() => setDeleting('all')}
            variant="outline"
          >
            <Trash2 />
            {t.agentMemory.clearAll}
          </Button>
        </SettingsRow>
      </SettingsSection>

      <SettingsSection description={t.agentMemory.feedbackDescription} title={t.agentMemory.feedbackTitle}>
        {feedback.length === 0 ? (
          <Nothing>{t.agentMemory.noFeedback}. {t.agentMemory.noFeedbackDescription}</Nothing>
        ) : feedback.map((row) => (
          <div className="py-3" key={row.id}>
            <div className="flex min-w-0 items-start justify-between gap-3">
              <div className="min-w-0">
                <p className="t-list text-foreground">
                  {row.feedback === 'positive'
                    ? t.agentMemory.feedbackPositive
                    : row.feedback === 'negative'
                      ? t.agentMemory.feedbackNegative
                      : t.agentMemory.feedbackNeutral}
                </p>
                <p className="mt-0.5 truncate t-mono text-muted-foreground">{row.run_id}</p>
              </div>
              <p className="shrink-0 t-meta text-muted-foreground">
                {formatMessageTimestamp(new Date(row.created_at * 1000).toISOString(), locale)}
              </p>
            </div>
            {row.reason ? <p className="mt-1 t-meta text-muted-foreground">{row.reason}</p> : null}
          </div>
        ))}
      </SettingsSection>

      <Dialog
        closeLabel={t.common.close}
        footer={(
          <>
            <Button onClick={() => setDeleting(null)} variant="outline">{t.common.cancel}</Button>
            <Button
              onClick={() => {
                const target = deleting
                setDeleting(null)
                if (target === 'all') void run('clear', memory.clearAll)
                else if (target) void run(target.id, () => memory.deleteMemory(target.id))
              }}
              variant="destructive"
            >
              {t.common.delete}
            </Button>
          </>
        )}
        onClose={() => setDeleting(null)}
        open={deleting !== null}
        title={deleting === 'all' ? t.agentMemory.clearQuestion : t.agentMemory.deleteQuestion}
      >
        {deleting !== null && deleting !== 'all' ? (
          <p className="whitespace-pre-wrap t-body text-foreground">{deleting.content}</p>
        ) : (
          <p className="t-body text-muted-foreground">{t.agentMemory.clearDescription}</p>
        )}
      </Dialog>
    </div>
  )
}

/** The line that stands where a list has no entry. */
function Nothing({ children }: { children: ReactNode }) {
  return <p className="py-3 t-meta text-muted-foreground">{children}</p>
}
