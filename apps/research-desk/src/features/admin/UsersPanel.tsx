import { type FormEvent, Fragment, useEffect, useId, useMemo, useState } from 'react'

import { AlertTriangle, Check, Copy, KeyRound, Plus, Trash2 } from '@/components/icons'
import {
  type AdminErasurePreview,
  type AdminUser,
  hasHttpStatus,
} from '@/api/inqtrixClient'
import { messageFromError } from '@/api/requestErrorText'
import { InitialsAvatar } from '@/components/ui/avatar'
import { Button } from '@/components/ui/button'
import {
  DataList,
  DataListBody,
  DataListCell,
  DataListChevron,
  DataListColumn,
  DataListDetail,
  DataListFact,
  DataListHead,
  DataListName,
  DataListRow,
} from '@/components/ui/data-list'
import { Dialog } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Switch } from '@/components/ui/switch'
import { State } from '@/components/ui/state'
import type { AuthMode } from '@/features/auth/authMode'
import {
  MIN_PASSWORD_LENGTH,
  isPasswordAcceptable,
} from '@/features/auth/passwordPolicy'
import { SectionIntro, SectionNotice } from '@/components/ui/settings-list'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import type { AccountErasureProgress } from './accountErasure'
import {
  canDisable,
  canSetRole,
  enableWarning,
  isErasing,
  isSelf,
  sortUsers,
} from './adminModel'
import { useAccountErasures } from './useAccountErasures'
import type { useAdminUsers } from './useAdminUsers'
import { copyTextToClipboard } from '@/lib/clipboard'
import { intlLocale } from '@/lib/time'
import { fill } from '@/i18n/fill'

function formatDate(seconds: number | null, locale: string): string | null {
  if (seconds == null) return null
  return new Date(seconds * 1000).toLocaleDateString(intlLocale(locale), {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
  })
}

/** A cryptographically-random, policy-passing initial password suggestion. */
function suggestPassword(): string {
  const alphabet =
    'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789-_'
  const bytes = new Uint32Array(20)
  crypto.getRandomValues(bytes)
  return Array.from(bytes, (value) => alphabet[value % alphabet.length]).join('')
}

/** The columns of the list: a narrow place shows who and in which state, one
 * with room the role as well, a wide one the last sign-in too. */
const COLUMNS = {
  narrow: 'minmax(0, 1fr) auto',
  roomy: 'minmax(0, 1.6fr) minmax(0, 1fr) 10rem',
  wide: 'minmax(0, 1.8fr) minmax(0, 1fr) 8rem 10rem',
}

/**
 * The accounts of this installation as a list: who, in which role, when
 * last signed in, in which state. An account is a few settings, so its row
 * opens in place: right under it stand the role, the switch that locks the
 * account and what else one does to it.
 */
export function UsersPanel({
  admin,
  mode,
  sessionUserId,
}: {
  admin: ReturnType<typeof useAdminUsers>
  mode: AuthMode
  sessionUserId: string | null
}) {
  const { locale, t } = useLocale()
  const a = t.adminUsers
  const { createUser, resetPassword, setDisabled, setRole, state } = admin
  const [createOpen, setCreateOpen] = useState(false)
  const [openId, setOpenId] = useState<string | null>(null)
  const [resetTarget, setResetTarget] = useState<AdminUser | null>(null)
  const [eraseTarget, setEraseTarget] = useState<AdminUser | null>(null)
  const [enableTarget, setEnableTarget] = useState<AdminUser | null>(null)
  const [retryError, setRetryError] = useState<string | null>(null)
  const detailId = useId()
  const rows = useMemo(() => sortUsers(state.users), [state.users])
  // Rows in their list order, so the erasures followed first are the ones
  // the administrator sees first.
  const erasures = useAccountErasures({
    enabled: state.available && !state.demo,
    onErased: () => void admin.reload(),
    users: rows,
  })
  const retryErasure = (userId: string) => {
    setRetryError(null)
    erasures.retry(userId).catch((error: unknown) => {
      setRetryError(messageFromError(error))
    })
  }
  // Passwords are set here only where the installation keeps them itself.
  const keepsPasswords = mode === 'local' || state.demo
  const nameOf = (user: AdminUser) => user.display_name ?? user.email ?? user.id
  const roleOf = (user: AdminUser) => (user.instance_role === 'admin' ? a.roleAdmin : a.roleUser)
  const lockReason = (guard: ReturnType<typeof canDisable>): string | undefined =>
    guard.allowed
      ? undefined
      : guard.reason === 'self'
        ? a.lockedSelf
        : a.lockedLastAdmin
  const setActive = (user: AdminUser, active: boolean) => {
    // Enabling what the identity system deleted or locked asks first: see
    // enableWarningCopy.
    if (active && enableWarning(user)) {
      setEnableTarget(user)
      return
    }
    void setDisabled(user.id, !active)
  }

  return (
    <div className="flex min-w-0 flex-col gap-4" data-admin-users>
      <SectionIntro
        action={keepsPasswords ? (
          <Button onClick={() => setCreateOpen(true)} type="button">
            <Plus />
            {a.createButton}
          </Button>
        ) : undefined}
      >
        {a.description}
      </SectionIntro>

      {state.mutationError ? <SectionNotice>{a.mutationFailed}</SectionNotice> : null}

      {/* A refresh that failed says so. Without this the panel would keep
          the rows it had and look perfectly current — the quieter half of
          the lie an empty state tells when it hides a failed load. */}
      {state.status === 'error' ? (
        <SectionNotice>{t.adminUsers.loadFailed}</SectionNotice>
      ) : null}

      {retryError ? <SectionNotice>{retryError}</SectionNotice> : null}

      {erasures.observationStopped ? (
        <p className="t-meta text-muted-foreground" role="status">
          {t.common.observationStopped(null)}
        </p>
      ) : null}

      {/* The skeleton belongs to the FIRST load only. Every mutation
          refetches the list, and swapping a filled list for a skeleton
          collapses the page height -- the scroll position falls to the
          top and the row just changed is off screen. Rows stay put while
          a refresh runs; they are replaced when the new list arrives. */}
      {state.status === 'loading' && rows.length === 0 ? (
        <div aria-busy="true" className="flex flex-col gap-2" data-admin-users-loading>
          <Skeleton className="h-control-lg" />
          <Skeleton className="h-control-lg" />
          <Skeleton className="h-control-lg" />
        </div>
      ) : rows.length === 0 ? (
        state.status === 'ready' && (
          <p className="py-6 text-center t-meta text-muted-foreground" data-admin-users-empty>{a.empty}</p>
        )
      ) : (
        <DataList columns={COLUMNS} data-admin-users-list label={a.title}>
          <DataListHead>
            <DataListColumn>{a.colUser}</DataListColumn>
            <DataListColumn from="roomy">{a.colRole}</DataListColumn>
            <DataListColumn from="wide">{a.colLastLogin}</DataListColumn>
            <DataListColumn>{a.colStatus}</DataListColumn>
          </DataListHead>
          <DataListBody>
            {rows.map((user) => {
              const self = isSelf(user, sessionUserId)
              // An account being erased is cut off already; nothing about it
              // can change any more.
              const erasing = isErasing(user)
              const open = openId === user.id
              const lastLogin = formatDate(user.last_login_at, locale) ?? a.neverLoggedIn
              return (
                <Fragment key={user.id}>
                  <DataListRow data-user={user.id} muted={erasing} open={open}>
                    <DataListName
                      aria-controls={open ? `${detailId}-${user.id}` : undefined}
                      aria-expanded={open}
                      detail={user.email}
                      leading={<InitialsAvatar className="size-6" displayName={user.display_name} email={user.email} />}
                      onClick={() => setOpenId(open ? null : user.id)}
                      title={self ? (
                        <>
                          {nameOf(user)}
                          <span className="text-muted-foreground" data-user-self> · {a.you}</span>
                        </>
                      ) : nameOf(user)}
                    />
                    <DataListCell className="t-list-regular text-muted-foreground" from="roomy">
                      <span className="truncate">{roleOf(user)}</span>
                    </DataListCell>
                    <DataListCell className="t-list-regular tabular-nums text-muted-foreground" from="wide">
                      {lastLogin}
                    </DataListCell>
                    <DataListCell className="justify-between">
                      {erasing ? (
                        <ErasureStatus brief onRetry={() => retryErasure(user.id)} progress={erasures.progress[user.id]} />
                      ) : (
                        <UserStatus brief user={user} />
                      )}
                      <DataListChevron />
                    </DataListCell>
                  </DataListRow>
                  {open ? (
                    <DataListDetail data-user-detail={user.id} id={`${detailId}-${user.id}`}>
                      <UserDetail
                        erasing={erasing}
                        lastLogin={lastLogin}
                        onErase={() => setEraseTarget(user)}
                        onResetPassword={keepsPasswords ? () => setResetTarget(user) : undefined}
                        onRetryErasure={() => retryErasure(user.id)}
                        onSetActive={(active) => setActive(user, active)}
                        onSetRole={(role) => void setRole(user.id, role)}
                        progress={erasures.progress[user.id]}
                        reasonAgainstDemoting={lockReason(canSetRole(rows, user, sessionUserId, 'user'))}
                        reasonAgainstDisabling={lockReason(canDisable(rows, user, sessionUserId))}
                        self={self}
                        user={user}
                      />
                    </DataListDetail>
                  ) : null}
                </Fragment>
              )
            })}
          </DataListBody>
        </DataList>
      )}

      {enableTarget ? (
        <EnableWarningDialog
          onCancel={() => setEnableTarget(null)}
          onConfirm={() => {
            void setDisabled(enableTarget.id, false)
            setEnableTarget(null)
          }}
          user={enableTarget}
        />
      ) : null}

      {eraseTarget ? (
        <EraseUserDialog
          onClose={() => setEraseTarget(null)}
          admin={admin}
          user={eraseTarget}
        />
      ) : null}

      {createOpen ? (
        <CreateUserDialog
          createUser={createUser}
          onClose={() => setCreateOpen(false)}
        />
      ) : null}

      {resetTarget ? (
        <ResetPasswordDialog
          onClose={() => setResetTarget(null)}
          resetPassword={resetPassword}
          user={resetTarget}
        />
      ) : null}
    </div>
  )
}

/**
 * What the open row of an account shows right under it: the role, the
 * switch that locks the account, and at the end what else one does to it.
 * What cannot be changed says why in words below. A fact whose column the
 * place has no room for stands here as well.
 */
export function UserDetail({
  erasing,
  lastLogin,
  onErase,
  onResetPassword,
  onRetryErasure,
  onSetActive,
  onSetRole,
  progress,
  reasonAgainstDemoting,
  reasonAgainstDisabling,
  self,
  user,
}: {
  erasing: boolean
  lastLogin: string
  onErase: () => void
  /** Absent where the identity system keeps the passwords. */
  onResetPassword: (() => void) | undefined
  onRetryErasure: () => void
  onSetActive: (active: boolean) => void
  onSetRole: (role: 'admin' | 'user') => void
  progress: AccountErasureProgress | undefined
  /** Why this account must stay an administrator, if it must. */
  reasonAgainstDemoting: string | undefined
  /** Why this account must stay active, if it must. */
  reasonAgainstDisabling: string | undefined
  self: boolean
  user: AdminUser
}) {
  const { t } = useLocale()
  const a = t.adminUsers
  // An account being erased is cut off already: its erasure is all there
  // is to see and to do.
  if (erasing) return <ErasureStatus onRetry={onRetryErasure} progress={progress} />
  const roleLocked = reasonAgainstDemoting !== undefined && user.instance_role === 'admin'
  const activeLocked = !user.disabled && reasonAgainstDisabling !== undefined
  // One sentence where both are locked for the same reason.
  const reasons = [...new Set([roleLocked ? reasonAgainstDemoting : undefined, activeLocked ? reasonAgainstDisabling : undefined])]
    .filter((reason): reason is string => reason !== undefined)
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
        <span className="flex items-center gap-2">
          <span className="t-meta text-muted-foreground">{a.colRole}</span>
          <Select
            disabled={roleLocked}
            onValueChange={(value) => onSetRole(value as 'admin' | 'user')}
            value={user.instance_role}
          >
            <SelectTrigger aria-label={`${a.colRole}: ${user.display_name || user.email || user.id}`} className="w-40" density="table">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="admin">{a.roleAdmin}</SelectItem>
              <SelectItem value="user">{a.roleUser}</SelectItem>
            </SelectContent>
          </Select>
        </span>
        <label className="flex items-center gap-2 t-list-regular">
          <Switch
            aria-label={user.disabled ? a.enable : a.disable}
            checked={!user.disabled}
            disabled={activeLocked}
            onCheckedChange={onSetActive}
          />
          {a.activeSwitch}
        </label>
        <DataListFact data-user-fact="last-login" label={a.colLastLogin} until="wide">
          <span className="tabular-nums">{lastLogin}</span>
        </DataListFact>
        <span className="ml-auto flex items-center gap-1" data-user-actions>
          {onResetPassword ? (
            <Button onClick={onResetPassword} size="sm" type="button" variant="ghost">
              <KeyRound />
              {a.resetButton}
            </Button>
          ) : null}
          <Button disabled={self} onClick={onErase} size="sm" type="button" variant="ghost">
            <Trash2 />
            {a.eraseButton}
          </Button>
        </span>
      </div>
      {reasons.map((reason) => (
        <p className="t-meta text-muted-foreground" data-user-locked key={reason}>{reason}</p>
      ))}
      {user.deprovisioned && user.erasure_pending ? (
        <p className="t-meta text-muted-foreground" data-user-hint>{a.erasurePendingHint}</p>
      ) : user.disabled && user.disabled_source === 'provisioning' ? (
        <p className="t-meta text-muted-foreground" data-user-hint>{a.statusDisabled} {a.disabledByProvisioning}.</p>
      ) : null}
    </div>
  )
}

/**
 * The state of an account that is not being erased: active, disabled and by
 * whom, or a tombstone of the identity system and whether its erasure still
 * waits for somebody to start it.
 */
export function UserStatus({ brief = false, user }: { brief?: boolean; user: AdminUser }) {
  const { t } = useLocale()
  const a = t.adminUsers
  if (user.deprovisioned) {
    return (
      <span className="flex min-w-0 flex-col items-start gap-0.5" data-user-state="deprovisioned">
        <State tone="attention">{a.statusDeprovisioned}</State>
        {user.erasure_pending ? (
          <>
            <span className="t-meta text-warning">{a.statusErasurePending}</span>
            {brief ? null : <span className="t-meta text-muted-foreground">{a.erasurePendingHint}</span>}
          </>
        ) : null}
      </span>
    )
  }
  return (
    <span className="flex min-w-0 flex-col items-start gap-0.5" data-user-state={user.disabled ? 'disabled' : 'active'}>
      <State tone={user.disabled ? undefined : 'done'}>
        {user.disabled ? a.statusDisabled : a.statusActive}
      </State>
      {user.disabled && user.disabled_source === 'provisioning' && !brief ? (
        <span className="t-meta text-muted-foreground">{a.disabledByProvisioning}</span>
      ) : null}
    </span>
  )
}

/**
 * What an administrator reads before enabling an account the identity
 * system deleted or locked; a tombstone names the role it comes back with,
 * since its identifier may belong to another person by now. `null` when
 * enabling needs no warning.
 */
export function enableWarningCopy(
  user: AdminUser,
  texts: ReturnType<typeof useLocale>['t'],
): { description: string; title: string } | null {
  const warning = enableWarning(user)
  if (warning === 'tombstone') {
    const role = user.instance_role === 'admin' ? texts.adminUsers.roleAdmin : texts.adminUsers.roleUser
    return {
      description: texts.adminUsers.enableTombstoneDescription(role),
      title: texts.adminUsers.enableTombstoneTitle,
    }
  }
  if (warning === 'provisioningLock') {
    return {
      description: texts.adminUsers.enableProvisioningLockDescription,
      title: texts.adminUsers.enableProvisioningLockTitle,
    }
  }
  return null
}

function EnableWarningDialog({
  onCancel,
  onConfirm,
  user,
}: {
  onCancel: () => void
  onConfirm: () => void
  user: AdminUser
}) {
  const { t } = useLocale()
  const copy = enableWarningCopy(user, t)
  if (copy === null) return null
  return (
    <Dialog
      closeLabel={t.common.cancel}
      description={user.email ?? undefined}
      onClose={onCancel}
      open
      title={copy.title}
    >
      <div className="space-y-4">
        <p className="t-body text-foreground">{copy.description}</p>
        <div className="flex items-center justify-end gap-2 pt-1">
          <Button onClick={onCancel} size="sm" type="button" variant="ghost">
            {t.common.cancel}
          </Button>
          <Button onClick={onConfirm} size="sm" type="button">
            {t.adminUsers.enableConfirm}
          </Button>
        </div>
      </div>
    </Dialog>
  )
}

function ResetPasswordDialog({
  onClose,
  resetPassword,
  user,
}: {
  onClose: () => void
  resetPassword: ReturnType<typeof useAdminUsers>['resetPassword']
  user: AdminUser
}) {
  const { t } = useLocale()
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [revealed, setRevealed] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError(null)
    setSubmitting(true)
    try {
      await resetPassword(user.id, password)
      setRevealed(password)
    } catch {
      setError(t.adminUsers.resetFailed)
      setSubmitting(false)
    }
  }

  if (revealed) {
    return (
      <Dialog
        closeLabel={t.adminUsers.done}
        description={user.email ?? undefined}
        dismissable={false}
        footer={
          <Button onClick={onClose} size="sm">
            {t.adminUsers.done}
          </Button>
        }
        onClose={onClose}
        open
        title={t.adminUsers.resetCreatedTitle}
      >
        <div className="rounded-md border border-warning/25 bg-warning/10 p-3">
          <p className="t-label text-foreground">
            {t.adminUsers.resetCreatedHint}
          </p>
          <div className="mt-2 flex items-center gap-2">
            <code className="t-mono flex-1 select-all break-all rounded bg-background px-2 py-1.5 text-foreground">
              {revealed}
            </code>
            <Button
              className="shrink-0 gap-1.5"
              onClick={() => {
                void copyTextToClipboard(revealed)
                setCopied(true)
              }}
              size="sm"
              variant="outline"
            >
              {copied ? <Check className="size-4" /> : <Copy className="size-4" />}
              {copied ? t.common.copied : t.adminUsers.copyPassword}
            </Button>
          </div>
        </div>
      </Dialog>
    )
  }

  const canSubmit = isPasswordAcceptable(password) && !submitting
  return (
    <Dialog
      closeLabel={t.common.cancel}
      description={t.adminUsers.resetDescription}
      onClose={onClose}
      open
      title={t.adminUsers.resetTitle(user.display_name ?? user.email ?? '')}
    >
      <form className="space-y-4" onSubmit={handleSubmit}>
        <div>
          <label className="t-label mb-1.5 block text-foreground" htmlFor="reset-password">
            {t.adminUsers.fieldPassword}
          </label>
          <div className="flex items-center gap-2">
            <Input
              autoComplete="new-password"
              autoFocus
              id="reset-password"
              onChange={(event) => setPassword(event.target.value)}
              type="text"
              value={password}
            />
            <Button
              className="shrink-0"
              onClick={() => setPassword(suggestPassword())}
              size="sm"
              type="button"
              variant="outline"
            >
              {t.adminUsers.generatePassword}
            </Button>
          </div>
          {password && !isPasswordAcceptable(password) ? (
            <p className="t-hint mt-1 text-warning">{`min. ${MIN_PASSWORD_LENGTH}`}</p>
          ) : null}
        </div>
        {error ? (
          <p className="flex gap-1.5 text-xs font-medium text-destructive" role="alert">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
            <span>{error}</span>
          </p>
        ) : null}
        <div className="flex items-center justify-end gap-2 pt-1">
          <Button onClick={onClose} size="sm" type="button" variant="ghost">
            {t.common.cancel}
          </Button>
          <Button
            className="bg-brand text-brand-foreground hover:bg-brand/90"
            disabled={!canSubmit}
            size="sm"
            type="submit"
          >
            {submitting ? t.adminUsers.resetting : t.adminUsers.resetSubmit}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

function CreateUserDialog({
  createUser,
  onClose,
}: {
  createUser: ReturnType<typeof useAdminUsers>['createUser']
  onClose: () => void
}) {
  const { t } = useLocale()
  const [email, setEmail] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [password, setPassword] = useState('')
  const [role, setRole] = useState<'admin' | 'user'>('user')
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [created, setCreated] = useState<{ email: string; password: string } | null>(null)
  const [copied, setCopied] = useState(false)

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError(null)
    setSubmitting(true)
    try {
      await createUser({
        email: email.trim(),
        password,
        instanceRole: role,
        displayName: displayName.trim() || undefined,
      })
      setCreated({ email: email.trim(), password })
    } catch (caught) {
      setError(
        hasHttpStatus(caught, 409)
          ? t.adminUsers.duplicateEmail
          : t.adminUsers.createFailed,
      )
      setSubmitting(false)
    }
  }

  if (created) {
    return (
      <Dialog
        closeLabel={t.adminUsers.done}
        dismissable={false}
        footer={
          <Button onClick={onClose} size="sm">
            {t.adminUsers.done}
          </Button>
        }
        onClose={onClose}
        open
        title={t.adminUsers.createdTitle}
      >
        <p className="t-meta text-muted-foreground">{created.email}</p>
        <div className="mt-3 rounded-md border border-warning/25 bg-warning/10 p-3">
          <p className="t-label text-foreground">{t.adminUsers.createdHint}</p>
          <div className="mt-2 flex items-center gap-2">
            <code className="t-mono flex-1 select-all break-all rounded bg-background px-2 py-1.5 text-foreground">
              {created.password}
            </code>
            <Button
              className="shrink-0 gap-1.5"
              onClick={() => {
                void copyTextToClipboard(created.password)
                setCopied(true)
              }}
              size="sm"
              variant="outline"
            >
              {copied ? <Check className="size-4" /> : <Copy className="size-4" />}
              {copied ? t.common.copied : t.adminUsers.copyPassword}
            </Button>
          </div>
        </div>
      </Dialog>
    )
  }

  const canSubmit =
    email.includes('@') && isPasswordAcceptable(password) && !submitting

  return (
    <Dialog
      closeLabel={t.common.cancel}
      description={t.adminUsers.createDescription}
      onClose={onClose}
      open
      title={t.adminUsers.createTitle}
    >
      <form className="space-y-4" onSubmit={handleSubmit}>
        <div>
          <label className="t-label mb-1.5 block text-foreground" htmlFor="admin-create-email">
            {t.adminUsers.fieldEmail}
          </label>
          <Input
            autoFocus
            id="admin-create-email"
            onChange={(event) => setEmail(event.target.value)}
            type="email"
            value={email}
          />
        </div>
        <div>
          <label className="t-label mb-1.5 block text-foreground" htmlFor="admin-create-name">
            {t.adminUsers.fieldDisplayName}
          </label>
          <Input
            id="admin-create-name"
            onChange={(event) => setDisplayName(event.target.value)}
            value={displayName}
          />
          <p className="t-hint mt-1 text-muted-foreground">
            {t.adminUsers.fieldDisplayNameHint}
          </p>
        </div>
        <div>
          <label className="t-label mb-1.5 block text-foreground" htmlFor="admin-create-password">
            {t.adminUsers.fieldPassword}
          </label>
          <div className="flex items-center gap-2">
            <Input
              autoComplete="new-password"
              id="admin-create-password"
              onChange={(event) => setPassword(event.target.value)}
              type="text"
              value={password}
            />
            <Button
              className="shrink-0"
              onClick={() => setPassword(suggestPassword())}
              size="sm"
              type="button"
              variant="outline"
            >
              {t.adminUsers.generatePassword}
            </Button>
          </div>
          {password && !isPasswordAcceptable(password) ? (
            <p className="t-hint mt-1 text-warning">
              {`min. ${MIN_PASSWORD_LENGTH}`}
            </p>
          ) : null}
        </div>
        <div>
          <label className="t-label mb-1.5 block text-foreground" htmlFor="admin-create-role">
            {t.adminUsers.fieldRole}
          </label>
          <Select onValueChange={(value) => setRole(value as 'admin' | 'user')} value={role}>
            <SelectTrigger className="w-full" id="admin-create-role">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="user">{t.adminUsers.roleUser}</SelectItem>
              <SelectItem value="admin">{t.adminUsers.roleAdmin}</SelectItem>
            </SelectContent>
          </Select>
        </div>
        {error ? (
          <p className="flex gap-1.5 text-xs font-medium text-destructive" role="alert">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
            <span>{error}</span>
          </p>
        ) : null}
        <div className="flex items-center justify-end gap-2 pt-1">
          <Button onClick={onClose} size="sm" type="button" variant="ghost">
            {t.common.cancel}
          </Button>
          <Button
            className="bg-brand text-brand-foreground hover:bg-brand/90"
            disabled={!canSubmit}
            size="sm"
            type="submit"
          >
            {submitting ? t.adminUsers.creating : t.adminUsers.createSubmit}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

/**
 * The confirmation for the one irreversible action in user management.
 *
 * It counts BEFORE it asks. An administrator deleting an account cannot
 * see what hangs off it — documents, tokens, shares, and the replies
 * colleagues wrote inside those documents — and a dialog that only says
 * "are you sure?" asks them to confirm something nobody can see. The
 * preview walks the same plan the erasure executes, so the number here
 * and the work there cannot drift apart.
 *
 * Two refusals are not styling: a preview that failed leaves the button
 * disabled (deleting on unknown scope is exactly the mistake this dialog
 * exists to prevent), and a blocked account shows the server's reasons
 * instead of a generic error, because each one names something a person
 * has to settle first.
 */
function EraseUserDialog({
  admin: { eraseUser, previewErasure, state },
  onClose,
  user,
}: {
  admin: ReturnType<typeof useAdminUsers>
  onClose: () => void
  user: AdminUser
}) {
  const { t } = useLocale()
  const [preview, setPreview] = useState<AdminErasurePreview | null>(null)
  const [previewFailed, setPreviewFailed] = useState(false)
  const [typed, setTyped] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    setPreview(null)
    setPreviewFailed(false)
    previewErasure(user.id)
      .then((result) => { if (current) setPreview(result) })
      .catch(() => { if (current) setPreviewFailed(true) })
    return () => { current = false }
  }, [previewErasure, user.id])

  const blocked = (preview?.blockers.length ?? 0) > 0
  // A mirrored identity can carry no address; the id is then the only
  // thing that identifies it, and confirming by id is still a deliberate
  // act rather than a reflex click.
  const confirmPhrase = (user.email ?? user.id).trim()
  const confirmed =
    typed.trim().toLowerCase() === confirmPhrase.toLowerCase()
  const canSubmit = Boolean(preview) && !blocked && confirmed && !busy

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!canSubmit) return
    setBusy(true)
    setError(null)
    try {
      await eraseUser(user.id)
      onClose()
    } catch (cause) {
      setError(
        cause instanceof Error && cause.message
          ? cause.message
          : t.adminUsers.eraseFailed,
      )
      setBusy(false)
    }
  }

  return (
    <Dialog
      closeLabel={t.common.close}
      // Mid-erasure the dialog must not be dismissable: the request is
      // already in flight and closing would hide its outcome.
      dismissable={!busy}
      onClose={() => { if (!busy) onClose() }}
      open
      title={t.adminUsers.eraseTitle(
        user.display_name || user.email || user.id,
      )}
    >
      <form className="space-y-3" onSubmit={submit}>
        <p className="t-body text-muted-foreground">
          {state.demo ? t.adminUsers.eraseDemo : t.adminUsers.eraseIntro}
        </p>

        {preview === null && !previewFailed ? (
          <p className="t-meta text-muted-foreground" role="status">
            {t.adminUsers.eraseCounting}
          </p>
        ) : null}

        {previewFailed ? (
          <p className="flex gap-1.5 t-meta font-medium text-destructive" role="alert">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
            <span>{t.adminUsers.eraseCountFailed}</span>
          </p>
        ) : null}

        {preview && !blocked && !state.demo ? <ErasePreviewSummary preview={preview} /> : null}

        {blocked ? (
          <div className="rounded-md border border-warning/25 bg-warning/10 p-3" role="alert">
            <p className="t-meta font-medium text-foreground">{t.adminUsers.eraseBlocked}</p>
            <ul className="mt-1 list-disc space-y-1 pl-4">
              {preview?.blockers.map((reason) => (
                <li className="t-meta text-muted-foreground" key={reason}>{reason}</li>
              ))}
            </ul>
          </div>
        ) : null}

        {preview && !blocked ? (
          <label className="block space-y-1">
            <span className="t-meta text-muted-foreground">
              {t.adminUsers.eraseConfirmLabel(confirmPhrase)}
            </span>
            <Input
              autoComplete="off"
              onChange={(event) => setTyped(event.target.value)}
              spellCheck={false}
              value={typed}
            />
          </label>
        ) : null}

        {error ? (
          <p className="flex gap-1.5 t-meta font-medium text-destructive" role="alert">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
            <span>{error}</span>
          </p>
        ) : null}

        <div className="flex justify-end gap-2 pt-1">
          <Button
            disabled={busy}
            onClick={onClose}
            size="sm"
            type="button"
            variant="ghost"
          >
            {t.common.cancel}
          </Button>
          <Button
            className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            disabled={!canSubmit}
            size="sm"
            type="submit"
          >
            {busy ? t.adminUsers.erasing : t.adminUsers.eraseSubmit}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}

/**
 * What the erasure reaches, in the confirmation: the rows it deletes and
 * clears, what goes through its own deletion together with the data it holds
 * outside the database, what stays in other people's documents under the
 * deleted-account placeholder, and the replies other people lose.
 */
export function ErasePreviewSummary({ preview }: { preview: AdminErasurePreview }) {
  const { t } = useLocale()
  return (
    <div className="rounded-md border border-warning/25 bg-warning/10 p-3 space-y-1.5">
      <p className="t-meta text-foreground">
        {fill(t.adminUsers.eraseSummary, { deleted: countLabel(preview.deleted_rows, t.adminUsers.eraseDeletedRowsOne, t.adminUsers.eraseDeletedRows), cleared: countLabel(preview.cleared_rows, t.adminUsers.eraseClearedRowsOne, t.adminUsers.eraseClearedRows) })}
      </p>
      {preview.delegated_rows > 0 ? (
        <p className="t-meta text-foreground" data-testid="erase-delegated">
          {countLabel(
            preview.delegated_rows,
            t.adminUsers.eraseDelegatedOne,
            t.adminUsers.eraseDelegated,
          )}
        </p>
      ) : null}
      {preview.reassigned_rows > 0 ? (
        <p className="t-meta text-foreground" data-testid="erase-reassigned">
          {countLabel(
            preview.reassigned_rows,
            t.adminUsers.eraseReassignedOne,
            t.adminUsers.eraseReassigned,
          )}
        </p>
      ) : null}
      {preview.foreign_rows > 0 ? (
        <p className="t-meta font-medium text-foreground" data-testid="erase-foreign-warning">
          {countLabel(
            preview.foreign_rows,
            t.adminUsers.eraseForeignWarningOne,
            t.adminUsers.eraseForeignWarning,
          )}
        </p>
      ) : null}
      <p className="t-hint text-muted-foreground">{t.adminUsers.eraseRetained}</p>
      <p className="t-hint text-muted-foreground">{t.adminUsers.eraseAsync}</p>
    </div>
  )
}

/**
 * The status of an account being erased: how far its erasure got, or why it
 * stopped with a way to try again. An erasure that is readable neither
 * through its operation nor through the account (it never got one, or
 * another administrator holds it) shows that the account is being erased
 * with the same way to try again: erasing the account again resumes it or
 * names who holds it.
 */
export function ErasureStatus({
  brief = false,
  onRetry,
  progress,
}: {
  /** In a row of the list: the state alone; the sheet says the rest. */
  brief?: boolean
  onRetry: () => void
  progress: AccountErasureProgress | undefined
}) {
  const { t } = useLocale()
  const a = t.adminUsers
  const retry = brief ? null : (
    <Button onClick={onRetry} size="sm" type="button" variant="outline">
      {t.common.retry}
    </Button>
  )
  if (progress?.state === 'failed') {
    return (
      <span className="flex min-w-0 flex-col items-start gap-1" data-user-state="erasure-failed">
        <span className="t-list-regular text-destructive">{t.common.deleteFailed}</span>
        {progress.error && !brief ? (
          <span className="t-meta text-muted-foreground">{progress.error}</span>
        ) : null}
        {retry}
      </span>
    )
  }
  const detail =
    progress?.state === 'running' && progress.phase
      ? a.erasureProgress(
          a.erasureStages[progress.phase],
          progress.completed,
          progress.total,
        )
      : null
  return (
    <span className="flex min-w-0 flex-col items-start gap-0.5" data-user-state="erasing">
      <State tone="attention">{a.erasing}</State>
      {detail ? (
        <span className="truncate t-meta tabular-nums text-muted-foreground">{detail}</span>
      ) : null}
      {progress?.state === 'unknown' ? retry : null}
    </span>
  )
}
