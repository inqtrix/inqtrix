import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'

import { ChevronRight } from '@/components/icons'
import { CountBadge } from '@/components/ui/count-badge'
import { NavRow } from '@/components/ui/nav-row'
import {
  Window,
  WindowBack,
  WindowBody,
  WindowDismiss,
  WindowHead,
  WindowMain,
  WindowNav,
  WindowSheets,
  WindowSplit,
  WindowTitle,
} from '@/components/ui/window'
import type { AuthMode } from '@/features/auth/authMode'
import { useQuotaMeterGate } from '@/features/quota/QuotaMeterContext'
import type {
  InqtrixCapabilities,
  InqtrixHealth,
  InqtrixStackModels,
  StackDiscoveryStatus,
} from '@/features/researchRuns/types'
import type { InboxShare } from '@/features/sharing/types'
import type { SharingInboxHandle } from '@/features/sharing/useSharingInbox'
import { useLocale } from '@/i18n/LocaleProvider'
import { cn } from '@/lib/utils'

import { StatusBadge } from '@/components/ui/status-badge'
import {
  SETTINGS_GROUPS,
  sectionToShow,
  sectionsOf,
  sectionAvailability,
  type SettingsAuthSession,
  type SettingsContext,
  type SettingsSectionId,
  type SettingsWindowKind,
} from './settingsSections'

/** A wish to open the settings or the administration: at a section, or where
 * the window was left. */
export type SettingsRequest = {
  /** Where the focus goes when the window closes. */
  returnFocusTo: HTMLElement | null
  section: SettingsSectionId | null
  window: SettingsWindowKind
}

/** The section each window shows the first time. */
const FIRST_SECTION: Record<SettingsWindowKind, SettingsSectionId> = { admin: 'admin-users', settings: 'general' }

type SettingsWindowProps = {
  apiCapabilities?: InqtrixCapabilities | null
  apiError: string | null
  apiHealth: InqtrixHealth | null
  apiKey: string
  /** The auth mode the shell resolved; the demo forces `none`. */
  authMode?: AuthMode
  /** The cookie session; its user's id decides what the account sees. */
  authSession?: SettingsAuthSession
  /** The person administers the instance: the role says so, or the demo. */
  instanceAdmin: boolean
  isDemoMode: boolean
  logoutError?: string | null
  onApiKeyChange: (apiKey: string) => void
  onClose: () => void
  onDemoModeChange: (enabled: boolean) => void
  /** Opens what a share points to, where it lives in the app. */
  onOpenSharedResource?: (share: InboxShare) => void
  onSsoLogin?: () => void
  onSsoLogout?: () => void
  onStackChange: (stack: string) => void
  /** Whether the server offers personal access tokens; unknown counts as yes. */
  patAvailable?: boolean
  /** `null` while the settings are closed. */
  request: SettingsRequest | null
  selectedStack: string
  /** The shared inbox of shares, or `null` where sharing is off. */
  sharing?: SharingInboxHandle | null
  sharingRefreshToken: number
  stackDiscoveryStatus: StackDiscoveryStatus
  /** The models of the chosen stack, from `GET /v1/stacks` (the demo: its seeded stack). */
  stackModels?: InqtrixStackModels
  stackOptions: string[]
  /** Work that is saved nowhere: changes of a project kept outside the server. */
  unsavedWork: boolean
}

const noShare = () => undefined

/**
 * The settings and the administration, each as a window over the work: the
 * sections on the left, the open one on the right. The settings are every
 * person's; the administration is a window of its own for those who
 * administer. The sections of both come from one list (settingsSections).
 * A window remembers its section and how far each was rolled for as long as
 * the app is open. On a phone it shows the list first and one section at a
 * time.
 */
export function SettingsWindow({ instanceAdmin, onClose, patAvailable, request, ...props }: SettingsWindowProps) {
  const { t } = useLocale()
  const quota = useQuotaMeterGate()
  const settings: SettingsContext = {
    apiCapabilities: props.apiCapabilities ?? null,
    apiError: props.apiError,
    apiHealth: props.apiHealth,
    apiKey: props.apiKey,
    authMode: props.authMode ?? 'none',
    authSession: props.authSession,
    isDemoMode: props.isDemoMode,
    logoutError: props.logoutError ?? null,
    onApiKeyChange: props.onApiKeyChange,
    onDemoModeChange: props.onDemoModeChange,
    onOpenSharedResource: props.onOpenSharedResource ?? noShare,
    onSsoLogin: props.onSsoLogin,
    onSsoLogout: props.onSsoLogout,
    onStackChange: props.onStackChange,
    selectedStack: props.selectedStack,
    sharingRefreshToken: props.sharingRefreshToken,
    stackDiscoveryStatus: props.stackDiscoveryStatus,
    stackModels: props.stackModels,
    stackOptions: props.stackOptions,
    unsavedWork: props.unsavedWork,
    ...sectionAvailability({
      authenticated: props.authSession?.status === 'authenticated',
      instanceAdmin,
      isDemoMode: props.isDemoMode,
      patAvailable,
      quota,
      sharing: props.sharing ?? null,
    }),
  }
  // Which window is shown, and where each one stands; a closed window keeps
  // its kind while it fades.
  const [kind, setKind] = useState<SettingsWindowKind>('settings')
  const [sectionIds, setSectionIds] = useState(FIRST_SECTION)
  // What a phone shows: the list of sections, or the open one.
  const [pane, setPane] = useState<'list' | 'section'>('list')
  const [adopted, setAdopted] = useState<SettingsRequest | null>(null)
  if (request !== adopted) {
    setAdopted(request)
    if (request) {
      const { section: wanted, window } = request
      setKind(window)
      if (wanted) setSectionIds((current) => ({ ...current, [window]: wanted }))
      setPane(wanted ? 'section' : 'list')
    }
  }
  const open = request !== null
  const sections = sectionsOf(kind, settings)
  const section = sectionToShow(sections, sectionIds[kind])
  const name = kind === 'admin' ? t.settings.admin : t.settings.title
  // A window with a single group is named after it. A phone's list shows the
  // window's name in its head, so the group's own heading stays away there.
  const namedByItsGroup = new Set(sections.map((entry) => entry.group)).size === 1

  const nameId = useId()
  const titleId = useId()
  const navRef = useRef<HTMLElement>(null)
  const backRef = useRef<HTMLButtonElement>(null)
  const bodyRef = useRef<HTMLDivElement>(null)
  const rolled = useRef(new Map<SettingsSectionId, number>())

  useLayoutEffect(() => {
    if (open && bodyRef.current) bodyRef.current.scrollTop = rolled.current.get(section.id) ?? 0
  }, [open, section.id])

  // The focus follows what is shown: on a phone the way back once a section
  // has opened, otherwise the open section's entry in the list. The window
  // takes the same control when it opens.
  const initialFocusRef = useRef<HTMLElement | null>(null)
  useLayoutEffect(() => {
    const back = backRef.current
    initialFocusRef.current = pane === 'section' && back && back.offsetParent !== null
      ? back
      : navRef.current?.querySelector<HTMLElement>('[aria-current="page"]') ?? null
  })
  useEffect(() => {
    if (open) initialFocusRef.current?.focus()
  }, [open, pane])

  const walk = (event: KeyboardEvent<HTMLElement>) => {
    const entries = [...event.currentTarget.querySelectorAll<HTMLElement>('[data-settings-entry]')]
    const at = entries.indexOf(document.activeElement as HTMLElement)
    const next = event.key === 'ArrowDown'
      ? entries[at + 1]
      : event.key === 'ArrowUp'
        ? entries[at - 1]
        : event.key === 'Home' ? entries[0] : event.key === 'End' ? entries[entries.length - 1] : undefined
    if (at < 0 || !next) return
    event.preventDefault()
    next.focus()
  }

  return (
    <Window
      initialFocusRef={initialFocusRef}
      labelledBy={`${nameId} ${titleId}`}
      onClose={onClose}
      open={open}
      returnFocusTarget={request?.returnFocusTo}
      // One size for both windows and every section: the widest table of the
      // administration decides it, and nothing jumps when a section opens.
      size="wide"
    >
      <WindowSplit data-pane={pane} data-settings={kind}>
        <WindowNav aria-label={t.settings.sectionsLabel} onKeyDown={walk} ref={navRef}>
          <WindowHead>
            <WindowTitle className="flex-1" id={nameId}>{name}</WindowTitle>
            <WindowDismiss label={t.common.close} onClose={onClose} />
          </WindowHead>
          {SETTINGS_GROUPS.map((group) => {
            const entries = sections.filter((entry) => entry.group === group.id)
            if (entries.length === 0) return null
            return (
              <div
                className={cn('flex flex-col gap-0.5', namedByItsGroup && 'max-sm:pt-2')}
                data-settings-group={group.id}
                key={group.id}
              >
                <h3 className={cn('px-1 pb-1 pt-3 t-caption text-muted-foreground', namedByItsGroup && 'max-sm:hidden')}>
                  {group.label(t)}
                </h3>
                {entries.map((entry) => {
                  const count = entry.count?.(settings) ?? 0
                  const label = entry.label(t)
                  return (
                    <NavRow
                      aria-label={count > 0 && entry.countLabel ? `${label}, ${entry.countLabel(count, t)}` : undefined}
                      className="max-sm:h-control-lg"
                      current={entry.id === section.id}
                      data-settings-entry={entry.id}
                      icon={entry.icon}
                      key={entry.id}
                      label={label}
                      onClick={() => {
                        setSectionIds((current) => ({ ...current, [kind]: entry.id }))
                        setPane('section')
                      }}
                      trailing={(
                        <span className="ml-auto flex shrink-0 items-center gap-1.5">
                          {count > 0 ? <CountBadge count={count} /> : null}
                          <ChevronRight aria-hidden className="icon-sm text-muted-foreground sm:hidden" />
                        </span>
                      )}
                    />
                  )
                })}
              </div>
            )
          })}
          <p className="mt-auto px-1 pt-3" data-settings-data>
            <StatusBadge
              density="table"
              label={props.isDemoMode ? t.settings.demoData : t.settings.localWorkspace}
              tone={props.isDemoMode ? 'brand' : 'neutral'}
            />
          </p>
        </WindowNav>
        <WindowMain>
          {/* Head and body stand where a section's sheet opens: a row of a
              list there shows its thing at the window's end. */}
          <WindowSheets>
            <WindowHead>
              <WindowBack label={t.common.back} onBack={() => setPane('list')} ref={backRef} />
              <WindowTitle className="flex-1" id={titleId}>{section.label(t)}</WindowTitle>
              <WindowDismiss label={t.common.close} onClose={onClose} />
            </WindowHead>
            <WindowBody
              onScroll={(event) => rolled.current.set(section.id, event.currentTarget.scrollTop)}
              ref={bodyRef}
            >
              <div
                className={cn('inqtrix-window-swap', section.layout === 'form' && 'inqtrix-window-reading')}
                data-settings-content={section.id}
                key={kind === 'admin' && settings.isDemoMode ? `demo-${section.id}` : section.id}
              >
                <section.Content settings={settings} />
              </div>
            </WindowBody>
          </WindowSheets>
        </WindowMain>
      </WindowSplit>
    </Window>
  )
}
