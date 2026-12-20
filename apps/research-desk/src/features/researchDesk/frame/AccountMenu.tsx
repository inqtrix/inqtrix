import { useId, type CSSProperties, type KeyboardEvent, type ReactNode } from 'react'

import {
  ChevronsUpDown,
  CircleUserRound,
  Download,
  FolderOpen,
  Languages,
  LoaderCircle,
  LogIn,
  LogOut,
  Save,
  Settings,
  Shield,
  SunMoon,
  Upload,
  type LucideIcon,
} from '@/components/icons'
import { InitialsAvatar } from '@/components/ui/avatar'
import { CountBadge } from '@/components/ui/count-badge'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuSegmentItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { type AuthMode, isCookieSessionMode } from '@/features/auth/authMode'
import type { AuthSessionState } from '@/features/auth/useAuthSession'
import type { ProjectConnection } from '@/features/project/types'
import { DEMO_OWNER } from '@/features/sharing/demoShares'
import { QuotaMeter } from '@/features/quota'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { LOCALE_NAMES, LOCALES, type Locale } from '@/i18n/locales'
import { cn } from '@/lib/utils'
import { useTheme, type ThemeMode } from '@/theme/ThemeProvider'
import { THEME_MODE_ICONS, THEME_MODES } from '@/theme/themes'

export type AccountMenuProps = {
  authMode: AuthMode
  canPersistProject: boolean
  dirty: boolean
  importPending: boolean
  isDemo: boolean
  isProjectActionPending: boolean
  onExportProject: () => void
  onImportProjectToServer: () => void
  onLoadProject: () => void
  onLogin: () => void
  onLogout: () => void
  /** Opens the administration; left out for whoever does not administer. */
  onOpenAdmin?: () => void
  onOpenQuota: () => void
  onOpenSettings: () => void
  onSaveProject: () => void
  /** Waiting share invitations, counted on the account and on Settings. */
  pendingShares: number
  /** The library's places, as tiles at the head of the menu. They stand here
   * on every surface, so the way to them never depends on the sidebar. */
  places: readonly AccountPlace[]
  projectConnection: ProjectConnection
  serverSyncEnabled: boolean
  session: AuthSessionState
}

export type AccountPlace = {
  /** Something there wants a look (a research runs or finished): a dot, and its words for assistive technology. */
  attention?: string
  current: boolean
  icon: LucideIcon
  label: string
  onSelect: () => void
}

type Identity = { displayName: string | null; email: string | null }

/** Demo shows its seeded owner; cookie sessions show the signed-in user. */
function identityFor(authMode: AuthMode, isDemo: boolean, session: AuthSessionState): Identity | null {
  if (isDemo) return { displayName: DEMO_OWNER.displayName, email: DEMO_OWNER.email }
  if (isCookieSessionMode(authMode) && session.status === 'authenticated') {
    return { displayName: session.user?.displayName ?? null, email: session.user?.email ?? null }
  }
  return null
}

/** The menu lies within the sidebar (frame.css, .inqtrix-account-menu): it
 * starts this many pixels before the account's row and ends as far above it,
 * and reaches as far past the row on the other side, so its entries stand
 * where the sidebar's rows stand. */
const MENU_INSET = 4

/** A menu entry stands like a row of the sidebar: its height, its icon on the
 * sidebar's icon axis, its text in the sidebar's text column. */
const rowClassName = 'h-control-sm gap-2 rounded-md px-1 py-0'
const rowTextClassName = 't-list-regular min-w-0 flex-1 truncate'

/**
 * The person at the foot of the sidebar: picture and name, and on click one
 * menu for what sits around the work rather than in it: the settings, theme
 * and language as switches, the project's file actions and sign-in. Only what
 * waits for the person shows on the account itself: unsaved changes of a
 * project kept outside the server and waiting share invitations. The state of
 * the server and of the sync is not the account's to tell (the frame's band
 * carries a failed sync, the views a missing server).
 */
export function AccountMenu(props: AccountMenuProps) {
  const { locale, setLocale, t } = useLocale()
  const { setTheme, theme } = useTheme()
  const identity = identityFor(props.authMode, props.isDemo, props.session)
  const name = identity?.displayName ?? identity?.email ?? t.frame.localUser
  // With the server the project saves itself; only a local one can wait.
  const unsaved = props.dirty && !props.serverSyncEnabled
  const waiting = props.pendingShares > 0
    ? countLabel(props.pendingShares, t.frame.waitingInvitationsOne, t.frame.waitingInvitations)
    : null
  const signIn = !props.isDemo && isCookieSessionMode(props.authMode) && props.session.status === 'anonymous'
  const signOut = props.isDemo || (isCookieSessionMode(props.authMode) && props.session.status === 'authenticated')
  const label = [`${t.frame.account}: ${name}`, unsaved ? t.topbar.unsavedProject : null, waiting]
    .filter((part) => part !== null)
    .join(', ')

  return (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <button
          aria-label={label}
          className={cn(
            'flex h-control-sm w-full min-w-0 items-center gap-2 rounded-md px-1 text-left text-foreground',
            'hover:bg-accent inqtrix-focus-inset data-[state=open]:bg-accent',
          )}
          data-account-trigger
          type="button"
        >
          {/* Avatar (20 px) and person icon (16 px) both centre on the sidebar's icon axis. */}
          <span className="relative shrink-0">
            {identity ? (
              <InitialsAvatar className="-mx-0.5" displayName={identity.displayName} email={identity.email} size="sm" />
            ) : (
              <CircleUserRound aria-hidden className="icon-md text-muted-foreground" />
            )}
            {unsaved ? (
              <span
                aria-hidden
                className="absolute -bottom-0.5 -right-0.5 size-1.5 rounded-full bg-brand ring-2 ring-background"
                data-account-unsaved
              />
            ) : null}
          </span>
          <span className="t-list-regular min-w-0 flex-1 truncate">{name}</span>
          {props.pendingShares > 0 ? <CountBadge count={props.pendingShares} data-account-badge /> : null}
          <ChevronsUpDown aria-hidden className="icon-sm shrink-0 text-muted-foreground" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        alignOffset={-MENU_INSET}
        className="inqtrix-account-menu flex min-w-0 flex-col gap-0.5 p-0.75"
        data-account-menu
        side="top"
        sideOffset={MENU_INSET}
      >
        {identity ? (
          <>
            <div className="flex items-center gap-2 px-1 py-1" data-account-identity>
              <InitialsAvatar className="-mx-0.5" displayName={identity.displayName} email={identity.email} size="sm" />
              <span className="min-w-0">
                <span className="t-list block truncate text-foreground">{name}</span>
                {identity.email && identity.email !== name ? (
                  <span className="t-meta block truncate text-muted-foreground">{identity.email}</span>
                ) : null}
              </span>
            </div>
            <DropdownMenuSeparator />
          </>
        ) : null}
        <DropdownMenuItem
          aria-label={waiting ? `${t.navigation.settings}, ${waiting}` : undefined}
          className={rowClassName}
          onSelect={props.onOpenSettings}
        >
          <Settings aria-hidden className="text-muted-foreground" />
          <span className={rowTextClassName}>{t.navigation.settings}</span>
          {props.pendingShares > 0 ? <CountBadge count={props.pendingShares} data-account-badge /> : null}
        </DropdownMenuItem>
        {props.onOpenAdmin ? (
          <DropdownMenuItem className={rowClassName} data-account-admin onSelect={props.onOpenAdmin}>
            <Shield aria-hidden className="text-muted-foreground" />
            <span className={rowTextClassName}>{t.settings.admin}</span>
          </DropdownMenuItem>
        ) : null}
        <QuotaMeter onSelect={props.onOpenQuota} placement="account" />
        <MenuSwitch
          icon={SunMoon}
          label={t.common.theme}
          name="theme"
          onValueChange={(value) => setTheme(value as ThemeMode)}
          options={THEME_OPTIONS.map(({ icon: Icon, value }) => ({
            content: <Icon aria-hidden className="icon-sm" />,
            label: t.common[value],
            value,
          }))}
          value={theme}
        />
        <MenuSwitch
          icon={Languages}
          label={t.common.language}
          name="language"
          onValueChange={(value) => setLocale(value as Locale)}
          options={LANGUAGE_OPTIONS.map(({ code, name: languageName, value }) => ({
            content: <span className="t-label">{code}</span>,
            label: languageName,
            value,
          }))}
          value={locale}
        />
        <DropdownMenuSeparator />
        {props.places.length > 0 ? (
          <>
            <div className="grid auto-cols-fr grid-flow-col gap-0.5" data-account-places>
              {props.places.map((place) => <PlaceTile key={place.label} place={place} />)}
            </div>
            <DropdownMenuSeparator />
          </>
        ) : null}
        <ProjectActionItem
          disabled={props.isProjectActionPending}
          icon={FolderOpen}
          label={props.serverSyncEnabled ? t.topbar.importFile : t.topbar.loadProject}
          onSelect={props.onLoadProject}
        />
        <ProjectActionItem
          disabled={props.isProjectActionPending}
          icon={props.isProjectActionPending ? LoaderCircle : Download}
          label={props.serverSyncEnabled ? t.topbar.exportBackup : t.topbar.exportProject}
          onSelect={props.onExportProject}
          spin={props.isProjectActionPending}
        />
        {!props.serverSyncEnabled ? (
          <ProjectActionItem
            disabled={props.isProjectActionPending || (!props.dirty && props.projectConnection.kind !== 'directory')}
            icon={props.isProjectActionPending ? LoaderCircle : Save}
            label={t.topbar.saveProject}
            onSelect={props.onSaveProject}
            spin={props.isProjectActionPending}
            trailing={unsaved ? (
              <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-brand" data-account-unsaved />
            ) : null}
          />
        ) : null}
        {!props.serverSyncEnabled && props.canPersistProject ? (
          <ProjectActionItem
            disabled={props.isProjectActionPending || props.importPending}
            icon={props.importPending ? LoaderCircle : Upload}
            label={t.topbar.importToServer}
            onSelect={props.onImportProjectToServer}
            spin={props.importPending}
          />
        ) : null}
        {signIn || signOut ? <DropdownMenuSeparator /> : null}
        {signIn ? (
          <DropdownMenuItem className={rowClassName} onSelect={props.onLogin}>
            <LogIn aria-hidden className="text-muted-foreground" />
            <span className={rowTextClassName}>{t.profile.signIn}</span>
          </DropdownMenuItem>
        ) : null}
        {signOut ? (
          <DropdownMenuItem className={rowClassName} onSelect={props.onLogout}>
            <LogOut aria-hidden className="text-muted-foreground" />
            <span className={rowTextClassName}>{t.profile.signOut}</span>
          </DropdownMenuItem>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

const THEME_OPTIONS: Array<{ icon: LucideIcon; value: ThemeMode }> = THEME_MODES
  .map((value) => ({ icon: THEME_MODE_ICONS[value], value }))

const LANGUAGE_OPTIONS: Array<{ code: string; name: string; value: Locale }> = LOCALES
  .map((value) => ({ ...LOCALE_NAMES[value], value }))

/** A place of the library as a tile: its icon above its name, the open one
 * on the surface of a chosen row with its icon filled. A name stands whole,
 * on two lines where it has two words and one is too narrow. */
function PlaceTile({ place }: { place: AccountPlace }) {
  const Icon = place.icon
  return (
    <DropdownMenuItem
      aria-current={place.current ? 'page' : undefined}
      className={cn('relative flex-col gap-1 rounded-md px-1 py-2', place.current && 'bg-accent')}
      data-account-place
      data-attention={place.attention ? '' : undefined}
      onKeyDown={(event) => {
        moveAlongRow(event)
        leaveRow(event)
      }}
      onSelect={place.onSelect}
    >
      <Icon aria-hidden className="text-muted-foreground" weight={place.current ? 'fill' : undefined} />
      <span className={cn('max-w-full text-center text-balance t-meta', place.current && 'font-medium')} data-account-place-name>{place.label}</span>
      {place.attention ? <span aria-label={place.attention} className="inqtrix-place-dot" role="img" /> : null}
    </DropdownMenuItem>
  )
}

/**
 * A row of the menu with its name and a segmented switch at its end, drawn
 * like the switch between Agent Desk and Editor. Each field is a choice of
 * the menu: the arrow keys up and down walk through the menu as everywhere,
 * left and right move along the switch, and a choice keeps the menu open so
 * the person sees it take effect and may switch back.
 */
function MenuSwitch({
  icon: Icon,
  label,
  name,
  onValueChange,
  options,
  value,
}: {
  icon: LucideIcon
  label: string
  name: string
  onValueChange: (value: string) => void
  options: Array<{ content: ReactNode; label: string; value: string }>
  value: string
}) {
  const labelId = useId()
  const style = {
    '--segment-count': options.length,
    '--segment-index': Math.max(0, options.findIndex((option) => option.value === value)),
  } as CSSProperties
  return (
    <div className="flex h-control-sm items-center gap-2 px-1" data-account-switch={name}>
      <Icon aria-hidden className="icon-md shrink-0 text-muted-foreground" />
      <span className={rowTextClassName} id={labelId}>{label}</span>
      <DropdownMenuRadioGroup
        aria-labelledby={labelId}
        className="inqtrix-segmented shrink-0"
        onValueChange={onValueChange}
        style={style}
        value={value}
      >
        {options.map((option) => (
          <DropdownMenuSegmentItem
            aria-label={option.label}
            className="inqtrix-segmented-item"
            key={option.value}
            onKeyDown={moveAlongRow}
            onSelect={(event) => event.preventDefault()}
            textValue={option.label}
            value={option.value}
          >
            {option.content}
          </DropdownMenuSegmentItem>
        ))}
      </DropdownMenuRadioGroup>
    </div>
  )
}

/** Left and right move the focus to the neighbouring field of a switch or to
 * the neighbouring tile; up and down walk through the menu as everywhere. */
function moveAlongRow(event: KeyboardEvent<HTMLDivElement>) {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  const fields = [...(event.currentTarget.parentElement?.querySelectorAll<HTMLElement>('[role^="menuitem"]') ?? [])]
  const next = fields[fields.indexOf(event.currentTarget) + (event.key === 'ArrowRight' ? 1 : -1)]
  if (!next) return
  event.preventDefault()
  next.focus()
}

/** Down and up leave a row of tiles for the entry below or above it, from
 * whichever tile: the tiles stand side by side, so the next one is neither
 * "below" nor "above". */
function leaveRow(event: KeyboardEvent<HTMLDivElement>) {
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  const tile = event.currentTarget
  const row = tile.parentElement
  const entries = [...(tile.closest('[role="menu"]')?.querySelectorAll<HTMLElement>('[role^="menuitem"]:not([data-disabled])') ?? [])]
  const outside = entries.filter((entry) => !row?.contains(entry))
  const next = event.key === 'ArrowDown'
    ? outside.find((entry) => (tile.compareDocumentPosition(entry) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0)
    : outside.findLast((entry) => (tile.compareDocumentPosition(entry) & Node.DOCUMENT_POSITION_PRECEDING) !== 0)
  if (!next) return
  event.preventDefault()
  next.focus()
}

function ProjectActionItem({
  disabled = false,
  icon: Icon,
  label,
  onSelect,
  spin = false,
  trailing = null,
}: {
  disabled?: boolean
  icon: LucideIcon
  label: string
  onSelect: () => void
  spin?: boolean
  trailing?: ReactNode
}) {
  return (
    <DropdownMenuItem
      className={rowClassName}
      disabled={disabled}
      onSelect={(event) => {
        if (disabled) {
          event.preventDefault()
          return
        }
        onSelect()
      }}
    >
      <Icon aria-hidden className={cn('text-muted-foreground', spin && 'animate-spin')} />
      <span className={rowTextClassName}>{label}</span>
      {trailing}
    </DropdownMenuItem>
  )
}
