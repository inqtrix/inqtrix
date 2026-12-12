import type { ComponentType } from 'react'

import {
  BrainCircuit,
  Gauge,
  KeyRound,
  Layers,
  LayoutGrid,
  Palette,
  Scale,
  ScrollText,
  Server,
  Share2,
  ShieldCheck,
  SlidersHorizontal,
  Users,
  type LucideIcon,
} from '@/components/icons'
import { AccessTokensPanel } from '@/features/admin/AccessTokensPanel'
import { AdminAuditSection } from '@/features/admin/AdminAuditSection'
import { AdminWorkspacesPanel } from '@/features/admin/AdminWorkspacesPanel'
import { seedSystemCapabilities, seedSystemHealth } from '@/features/admin/demo'
import { RunBindingsPanel } from '@/features/admin/RunBindingsPanel'
import { SystemStatusPanel } from '@/features/admin/SystemStatusPanel'
import { useAdminSystemRuntime } from '@/features/admin/useAdminSystemRuntime'
import { useAdminUsers } from '@/features/admin/useAdminUsers'
import { useAdminWorkspaces } from '@/features/admin/useAdminWorkspaces'
import { usePatTokens } from '@/features/admin/usePatTokens'
import { UsersPanel } from '@/features/admin/UsersPanel'
import type { AuthMode } from '@/features/auth/authMode'
import { quotaAdminAvailable } from '@/features/quota/admin'
import { QuotaAdminPanel } from '@/features/quota/QuotaAdminPanel'
import { useQuotaAdmin } from '@/features/quota/useQuotaAdmin'
import type {
  InqtrixCapabilities,
  InqtrixHealth,
  InqtrixStackModels,
  StackDiscoveryStatus,
} from '@/features/researchRuns/types'
import { DEMO_OWNER } from '@/features/sharing/demoShares'
import { SharingPanel } from '@/features/sharing/SharingPanel'
import type { InboxShare } from '@/features/sharing/types'
import type { SharingInboxHandle } from '@/features/sharing/useSharingInbox'
import { countLabel } from '@/i18n/plural'
import type { TranslationDictionary } from '@/i18n/translations'

import { AgentMemorySection } from './sections/AgentMemorySection'
import { AppearanceSection } from './sections/AppearanceSection'
import { ConnectionSection } from './sections/ConnectionSection'
import { GeneralSection } from './sections/GeneralSection'
import { LicensingSection } from './sections/LicensingSection'
import { SecuritySection } from './sections/SecuritySection'

export type SettingsAuthSession = {
  status: string
  user: {
    displayName: string | null
    email: string | null
    id: string
    role: string
  } | null
}

/** What the sections of the settings read and change: the server's answers,
 * the account, and the choices the shell keeps. */
export type SettingsContext = {
  apiCapabilities: InqtrixCapabilities | null
  apiError: string | null
  apiHealth: InqtrixHealth | null
  apiKey: string
  /** The auth mode the shell resolved; the demo forces `none`. */
  authMode: AuthMode
  authSession?: SettingsAuthSession
  /** The one axis of administration: the instance role, or the demo. */
  instanceAdmin: boolean
  isDemoMode: boolean
  logoutError: string | null
  onApiKeyChange: (apiKey: string) => void
  onDemoModeChange: (enabled: boolean) => void
  /** Opens what a share points to, where it lives in the app. */
  onOpenSharedResource: (share: InboxShare) => void
  onSsoLogin?: () => void
  onSsoLogout?: () => void
  onStackChange: (stack: string) => void
  /** Quotas are administered: the capability is on and the person may. */
  quotaAdmin: boolean
  selectedStack: string
  /** The shared inbox of shares, or `null` where sharing is off. */
  sharing: SharingInboxHandle | null
  sharingRefreshToken: number
  stackDiscoveryStatus: StackDiscoveryStatus
  /** The models of the chosen stack, from `GET /v1/stacks` (the demo: its seeded stack). */
  stackModels?: InqtrixStackModels
  stackOptions: string[]
  /** Personal access tokens are offered: any signed-in session, or the demo. */
  tokens: boolean
  /** Work that is saved nowhere: changes of a project kept outside the server. */
  unsavedWork: boolean
}

export type SettingsSectionId =
  | 'access-tokens'
  | 'admin-audit'
  | 'admin-system'
  | 'admin-users'
  | 'admin-workspaces'
  | 'agent-memory'
  | 'appearance'
  | 'connection'
  | 'general'
  | 'licensing'
  | 'quotas'
  | 'security'
  | 'sharing'

export type SettingsGroupId = 'account' | 'app' | 'admin' | 'about'

/** What decides which sections a person has: the windows read it from their
 * context, and the search, which names the sections outside the windows,
 * from the same answers of the shell. */
export type SectionAvailability = Pick<SettingsContext, 'instanceAdmin' | 'quotaAdmin' | 'sharing' | 'tokens'>

/** Whether a person has access tokens of their own: in the demo, and in any
 * signed-in session the server offers them to. */
export function tokensAvailable({
  authenticated,
  isDemoMode,
  patAvailable,
}: {
  authenticated: boolean
  isDemoMode: boolean
  patAvailable: boolean | undefined
}): boolean {
  return isDemoMode || (authenticated && patAvailable !== false)
}

/** Which sections a person has, from the answers of the shell; the windows
 * and the search read it from here alike. */
export function sectionAvailability({
  authenticated,
  instanceAdmin,
  isDemoMode,
  patAvailable,
  quota,
  sharing,
}: {
  authenticated: boolean
  instanceAdmin: boolean
  isDemoMode: boolean
  patAvailable: boolean | undefined
  /** The gate of the quota meter: on in the demo and where the server meters. */
  quota: { demo: boolean; enabled: boolean }
  sharing: SectionAvailability['sharing']
}): SectionAvailability {
  return {
    instanceAdmin,
    quotaAdmin: quotaAdminAvailable(quota, instanceAdmin),
    sharing,
    // Tokens belong to the person, not to administration: any signed-in
    // session has its own, and so has the demo.
    tokens: tokensAvailable({ authenticated, isDemoMode, patAvailable }),
  }
}

/**
 * A section of the settings. The window draws its navigation, its title and
 * its content from this list, so a new section is one entry here. A section's
 * content loads what it shows itself, while it is open.
 */
export type SettingsSection = {
  /** Left out, the section is always there. */
  available?: (settings: SectionAvailability) => boolean
  Content: ComponentType<{ settings: SettingsContext }>
  /** What waits for the person in this section, counted at its entry. */
  count?: (settings: SettingsContext) => number
  /** The count in words, for the entry's name. */
  countLabel?: (count: number, t: TranslationDictionary) => string
  group: SettingsGroupId
  icon: LucideIcon
  id: SettingsSectionId
  label: (t: TranslationDictionary) => string
  /** A form reads in a column; a table takes the wide window and all of it. */
  layout: 'form' | 'table'
}

export const SETTINGS_GROUPS: ReadonlyArray<{ id: SettingsGroupId; label: (t: TranslationDictionary) => string }> = [
  { id: 'account', label: (t) => t.settings.account },
  { id: 'app', label: (t) => t.settings.application },
  { id: 'admin', label: (t) => t.settings.admin },
  { id: 'about', label: (t) => t.settings.about },
]

function SharingSection({ settings }: { settings: SettingsContext }) {
  if (!settings.sharing) return null
  const owner = settings.isDemoMode ? DEMO_OWNER : settings.authSession?.user
  return (
    <SharingPanel
      demo={settings.isDemoMode}
      onOpen={settings.onOpenSharedResource}
      ownerEmail={owner?.email ?? null}
      ownerName={owner?.displayName ?? null}
      refreshToken={settings.sharingRefreshToken}
      sharing={settings.sharing}
    />
  )
}

function AccessTokensSection({ settings }: { settings: SettingsContext }) {
  const tokens = usePatTokens({ demo: settings.isDemoMode, enabled: settings.tokens })
  return <AccessTokensPanel tokens={tokens} />
}

function UsersSection({ settings }: { settings: SettingsContext }) {
  const admin = useAdminUsers({ demo: settings.isDemoMode, enabled: settings.instanceAdmin })
  // In the demo the signed-in person is the seeded owner.
  const sessionUserId = settings.isDemoMode ? DEMO_OWNER.userId : settings.authSession?.user?.id ?? null
  return <UsersPanel admin={admin} mode={settings.authMode} sessionUserId={sessionUserId} />
}

function WorkspacesSection({ settings }: { settings: SettingsContext }) {
  const users = useAdminUsers({ demo: settings.isDemoMode, enabled: settings.instanceAdmin })
  const admin = useAdminWorkspaces({ demo: settings.isDemoMode, enabled: settings.instanceAdmin })
  // In the demo the signed-in person is the seeded owner.
  const sessionUserId = settings.isDemoMode ? DEMO_OWNER.userId : settings.authSession?.user?.id ?? null
  return <AdminWorkspacesPanel admin={admin} sessionUserId={sessionUserId} users={users.state.users} />
}

function QuotasSection({ settings }: { settings: SettingsContext }) {
  const admin = useQuotaAdmin({ instanceAdmin: settings.instanceAdmin })
  // The accounts of the installation: a limit can be set for somebody who
  // has used nothing yet and so is not in the list.
  const users = useAdminUsers({ demo: settings.isDemoMode, enabled: settings.instanceAdmin })
  return <QuotaAdminPanel admin={admin} users={users.state.users} />
}

function SystemSection({ settings }: { settings: SettingsContext }) {
  const runtime = useAdminSystemRuntime({ demo: settings.isDemoMode, enabled: settings.instanceAdmin })
  return (
    <div className="flex min-w-0 flex-col gap-6">
      <SystemStatusPanel
        capabilities={settings.isDemoMode ? seedSystemCapabilities() : settings.apiCapabilities}
        health={settings.isDemoMode ? seedSystemHealth() : settings.apiHealth}
        modelCount={settings.stackModels?.models_catalog?.length ?? 0}
        runtime={runtime.state.runtime}
        runtimeError={runtime.state.error}
        runtimeStatus={runtime.state.status}
      />
      <RunBindingsPanel demo={settings.isDemoMode} />
    </div>
  )
}

function AuditSection({ settings }: { settings: SettingsContext }) {
  const runtime = useAdminSystemRuntime({ demo: settings.isDemoMode, enabled: settings.instanceAdmin })
  return (
    <AdminAuditSection
      demo={settings.isDemoMode}
      enabled={settings.instanceAdmin}
      traceUiConfigured={runtime.state.runtime?.observability?.ui_link_configured ?? false}
    />
  )
}

const forAdmins = (settings: SectionAvailability) => settings.instanceAdmin

export const SETTINGS_SECTIONS: readonly SettingsSection[] = [
  { Content: GeneralSection, group: 'account', icon: SlidersHorizontal, id: 'general', label: (t) => t.settings.general, layout: 'form' },
  { Content: SecuritySection, group: 'account', icon: ShieldCheck, id: 'security', label: (t) => t.settings.security, layout: 'form' },
  { Content: AgentMemorySection, group: 'account', icon: BrainCircuit, id: 'agent-memory', label: (t) => t.agentMemory.navLabel, layout: 'form' },
  {
    available: (settings) => settings.sharing !== null,
    Content: SharingSection,
    count: (settings) => settings.sharing?.pendingCount ?? 0,
    countLabel: (count, t) => countLabel(count, t.frame.waitingInvitationsOne, t.frame.waitingInvitations),
    group: 'account',
    icon: Share2,
    id: 'sharing',
    label: (t) => t.sharingManagement.navLabel,
    layout: 'form',
  },
  {
    available: (settings) => settings.tokens,
    Content: AccessTokensSection,
    group: 'account',
    icon: KeyRound,
    id: 'access-tokens',
    label: (t) => t.adminTokens.navLabel,
    // A list, like the lists of the administration: it takes the window's width.
    layout: 'table',
  },
  { Content: AppearanceSection, group: 'app', icon: Palette, id: 'appearance', label: (t) => t.settings.appearance, layout: 'form' },
  { Content: ConnectionSection, group: 'app', icon: Server, id: 'connection', label: (t) => t.settings.connection, layout: 'form' },
  { available: forAdmins, Content: UsersSection, group: 'admin', icon: Users, id: 'admin-users', label: (t) => t.adminUsers.navLabel, layout: 'table' },
  {
    available: forAdmins,
    Content: WorkspacesSection,
    group: 'admin',
    icon: LayoutGrid,
    id: 'admin-workspaces',
    label: (t) => t.adminWorkspaces.navLabel,
    layout: 'table',
  },
  {
    available: (settings) => settings.quotaAdmin,
    Content: QuotasSection,
    group: 'admin',
    icon: Gauge,
    id: 'quotas',
    label: (t) => t.quotaAdmin.navLabel,
    layout: 'table',
  },
  { available: forAdmins, Content: SystemSection, group: 'admin', icon: Layers, id: 'admin-system', label: (t) => t.adminSystem.navLabel, layout: 'table' },
  {
    available: forAdmins,
    Content: AuditSection,
    group: 'admin',
    icon: ScrollText,
    id: 'admin-audit',
    label: (t) => t.adminSystem.auditNavLabel,
    layout: 'table',
  },
  { Content: LicensingSection, group: 'about', icon: Scale, id: 'licensing', label: (t) => t.settings.licensing, layout: 'form' },
]

/** The two windows the sections stand in: the settings, which are every
 * person's, and the administration, which only those open who administer. */
export type SettingsWindowKind = 'settings' | 'admin'

/** The sections a person has in a window, in the order of the list. The group
 * of administration is the administration's window; every other group stands
 * in the settings. */
export function sectionsOf(kind: SettingsWindowKind, settings: SectionAvailability): SettingsSection[] {
  return SETTINGS_SECTIONS.filter((section) => (
    (section.group === 'admin') === (kind === 'admin') && (section.available?.(settings) ?? true)
  ))
}

/** The section the window shows: the wanted one if the person has it, else
 * the first. */
export function sectionToShow(sections: readonly SettingsSection[], wanted: SettingsSectionId): SettingsSection {
  return sections.find((section) => section.id === wanted) ?? sections[0]
}
