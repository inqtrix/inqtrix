import { Fragment, type ReactNode, useEffect, useId, useMemo, useRef, useState } from 'react'

import { LayoutGrid, MoreHorizontal, PencilLine, Plus, Trash2, X } from '@/components/icons'
import type { AdminUser, AdminWorkspace, WorkspaceMember, WorkspaceRoleValue } from '@/api/inqtrixClient'
import { InitialsAvatar } from '@/components/ui/avatar'
import { Button } from '@/components/ui/button'
import {
  DataList,
  DataListBody,
  DataListCell,
  DataListChevron,
  DataListColumn,
  DataListDetail,
  DataListHead,
  DataListName,
  DataListRow,
} from '@/components/ui/data-list'
import { Dialog } from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { IconTile } from '@/components/ui/icon-tile'
import { Input } from '@/components/ui/input'
import { SearchField } from '@/components/ui/search-field'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { SheetBody, SheetHead, SheetTitle } from '@/components/ui/sheet'
import { Skeleton } from '@/components/ui/skeleton'
import { WindowSheet } from '@/components/ui/window'
import { SectionIntro, SectionNotice } from '@/components/ui/settings-list'
import { useLocale } from '@/i18n/LocaleProvider'
import type { useAdminWorkspaces } from './useAdminWorkspaces'
import { candidateUsers, sortMembers, wouldOrphanLastOwner } from './workspaceModel'

/** The columns of the list: a workspace and how many people work in it. */
const COLUMNS = {
  narrow: 'minmax(0, 1fr) auto',
  roomy: 'minmax(0, 1fr) 10rem',
  wide: 'minmax(0, 1fr) 10rem',
}

/** The columns of a workspace's members: who, and in which role. */
const MEMBER_COLUMNS = {
  narrow: 'minmax(0, 1fr) auto',
  roomy: 'minmax(0, 1.6fr) 10rem',
  wide: 'minmax(0, 1.6fr) 10rem',
}

/** The matches of the search for a person: who, and the sign that adds. */
const MATCH_COLUMNS = {
  narrow: 'minmax(0, 1fr) auto',
  roomy: 'minmax(0, 1fr) auto',
  wide: 'minmax(0, 1fr) auto',
}

const ROLE_ORDER: WorkspaceRoleValue[] = [
  'viewer',
  'commenter',
  'editor',
  'owner',
]

const SEARCH_DEBOUNCE_MS = 200
const MIN_QUERY_LENGTH = 2
const MAX_RESULTS = 8

const shownName = (person: { display_name: string | null; email: string | null }, id: string) =>
  person.display_name ?? person.email ?? id

/**
 * The workspaces of this installation as a list: a workspace and how many
 * people work in it. A workspace has content of its own, its members, so
 * its row opens a sheet at the window's end: there stand the members as a
 * list, the search that adds a person, and in the head what one does to the
 * workspace itself. A member is a role and no more, so a member's row opens
 * in place.
 */
export function AdminWorkspacesPanel({
  admin,
  sessionUserId,
  users,
}: {
  admin: ReturnType<typeof useAdminWorkspaces>
  sessionUserId: string | null
  users: AdminUser[]
}) {
  const { t } = useLocale()
  const w = t.adminWorkspaces
  const { loadMembers, state } = admin
  const [openId, setOpenId] = useState<string | null>(null)
  const [naming, setNaming] = useState<{ workspace: AdminWorkspace | null } | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<AdminWorkspace | null>(null)
  const titleId = useId()
  const moreRef = useRef<HTMLButtonElement>(null)

  // The members of the open workspace (the demo has them from the start).
  useEffect(() => {
    if (openId) void loadMembers(openId)
  }, [loadMembers, openId])

  if (!state.available) {
    return <p className="t-meta text-muted-foreground">{w.notAdmin}</p>
  }

  // A workspace that is gone closes its sheet.
  const opened = state.workspaces.find((workspace) => workspace.workspace_id === openId) ?? null
  const failure = state.mutationError
    ? state.mutationError === 'last_owner'
      ? w.lastOwner
      : w.mutationFailed
    : null

  const submitName = async (name: string) => {
    const renamed = naming?.workspace
    setNaming(null)
    if (renamed) {
      await admin.renameWorkspace(renamed.workspace_id, name)
      return
    }
    // A new workspace opens at once: one creates it to add people.
    const created = await admin.createWorkspace(name)
    if (typeof created === 'string') setOpenId(created)
  }

  return (
    <div className="flex min-w-0 flex-col gap-4" data-admin-workspaces>
      <SectionIntro
        action={(
          <Button onClick={() => setNaming({ workspace: null })} type="button">
            <Plus />
            {w.newWorkspace}
          </Button>
        )}
      >
        {w.description}
      </SectionIntro>

      {/* A load that failed says so: an empty list would claim there are no
          workspaces. */}
      {state.status === 'error' ? <SectionNotice>{w.loadFailed}</SectionNotice> : null}

      {/* What went wrong stands where the person looks: in the open sheet,
          or here while none is open. */}
      {failure && !opened ? <SectionNotice>{failure}</SectionNotice> : null}

      {state.status === 'loading' && state.workspaces.length === 0 ? (
        <div aria-busy="true" className="flex flex-col gap-2" data-admin-workspaces-loading>
          <Skeleton className="h-control-lg" />
          <Skeleton className="h-control-lg" />
          <Skeleton className="h-control-lg" />
        </div>
      ) : state.workspaces.length === 0 ? (
        state.status === 'error' ? null : (
          <p className="py-6 text-center t-meta text-muted-foreground" data-admin-workspaces-empty>
            {w.noWorkspaces} {w.noWorkspacesHint}
          </p>
        )
      ) : (
        <DataList columns={COLUMNS} data-admin-workspaces-list label={w.navLabel}>
          <DataListHead>
            <DataListColumn>{w.colName}</DataListColumn>
            <DataListColumn>{w.colMembers}</DataListColumn>
          </DataListHead>
          <DataListBody>
            {state.workspaces.map((workspace) => (
              <DataListRow
                current={workspace.workspace_id === opened?.workspace_id}
                data-workspace={workspace.workspace_id}
                key={workspace.workspace_id}
              >
                <DataListName
                  leading={<IconTile icon={LayoutGrid} size="sm" tone="quiet" />}
                  onClick={() => setOpenId(workspace.workspace_id)}
                  title={workspace.name}
                />
                <DataListCell className="t-list-regular tabular-nums text-muted-foreground" data-workspace-count>
                  {workspace.member_count}
                </DataListCell>
              </DataListRow>
            ))}
          </DataListBody>
        </DataList>
      )}

      <WindowSheet
        labelledBy={titleId}
        name="workspace"
        onClose={() => setOpenId(null)}
        open={opened !== null}
        resizeLabel={t.common.resizeSheet}
        subject={opened?.workspace_id}
      >
        {opened ? (
          <>
            <SheetHead backLabel={t.common.back} closeLabel={t.common.close} onClose={() => setOpenId(null)}>
              <IconTile icon={LayoutGrid} size="sm" tone="quiet" />
              <SheetTitle className="ml-1" id={titleId}>{opened.name}</SheetTitle>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    aria-label={w.more(opened.name)}
                    data-workspace-more
                    ref={moreRef}
                    size="icon"
                    type="button"
                    variant="ghost"
                  >
                    <MoreHorizontal />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={() => setNaming({ workspace: opened })}>
                    <PencilLine aria-hidden className="text-muted-foreground" />
                    {w.rename}
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    className="text-destructive focus:text-destructive"
                    onSelect={() => setDeleteTarget(opened)}
                  >
                    <Trash2 aria-hidden />
                    {w.deleteWorkspace}
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </SheetHead>
            <SheetBody className="inqtrix-place flex flex-col gap-4" data-workspace-sheet={opened.workspace_id}>
              {failure ? <SectionNotice>{failure}</SectionNotice> : null}
              <WorkspaceMembers
                members={state.members[opened.workspace_id]}
                name={opened.name}
                onAdd={(candidate, role) => void admin.addMember(
                  opened.workspace_id,
                  { display_name: candidate.display_name, email: candidate.email, user_id: candidate.id },
                  role,
                )}
                onRemove={(userId) => void admin.removeMember(opened.workspace_id, userId)}
                onSetRole={(userId, role) => void admin.setMemberRole(opened.workspace_id, userId, role)}
                sessionUserId={sessionUserId}
                users={users}
              />
            </SheetBody>
          </>
        ) : null}
      </WindowSheet>

      {naming ? (
        <NameDialog
          description={naming.workspace ? undefined : w.createDescription}
          initial={naming.workspace?.name ?? ''}
          onClose={() => setNaming(null)}
          onSubmit={(name) => void submitName(name)}
          returnFocusTarget={naming.workspace ? moreRef.current : undefined}
          submitLabel={naming.workspace ? t.common.save : w.create}
          title={naming.workspace ? w.renameTitle : w.newWorkspace}
        />
      ) : null}

      {deleteTarget ? (
        <Dialog
          closeLabel={t.common.close}
          footer={(
            <>
              <Button onClick={() => setDeleteTarget(null)} type="button" variant="ghost">{t.common.cancel}</Button>
              <Button
                data-workspace-delete-confirm
                onClick={() => {
                  void admin.deleteWorkspace(deleteTarget.workspace_id)
                  setDeleteTarget(null)
                  setOpenId(null)
                }}
                type="button"
                variant="destructive"
              >
                {t.common.delete}
              </Button>
            </>
          )}
          onClose={() => setDeleteTarget(null)}
          open
          returnFocusTarget={moreRef.current}
          title={w.deleteConfirm(deleteTarget.name)}
        >
          <p className="t-body text-foreground">{w.deleteHint}</p>
        </Dialog>
      ) : null}
    </div>
  )
}

/**
 * What the sheet of a workspace shows: first the search that adds a person,
 * then the members as a list. A member's row opens in place and shows the
 * role and the way out of the workspace.
 */
export function WorkspaceMembers({
  members,
  name,
  onAdd,
  onRemove,
  onSetRole,
  sessionUserId,
  users,
}: {
  /** Absent while the members are loading. */
  members: WorkspaceMember[] | undefined
  /** The workspace's name, for the list's own name. */
  name: string
  onAdd: (candidate: AdminUser, role: WorkspaceRoleValue) => void
  onRemove: (userId: string) => void
  onSetRole: (userId: string, role: WorkspaceRoleValue) => void
  sessionUserId: string | null
  /** The accounts of the installation: whom the search can add. */
  users: AdminUser[]
}) {
  const { t } = useLocale()
  const w = t.adminWorkspaces
  const [openMember, setOpenMember] = useState<string | null>(null)
  const detailId = useId()
  const listRef = useRef<HTMLDivElement>(null)
  const rows = useMemo(() => sortMembers(members ?? []), [members])
  const memberIds = useMemo(() => new Set(rows.map((member) => member.user_id)), [rows])

  const remove = (userId: string) => {
    // The row is about to go: the keyboard moves on to its neighbour, or to
    // the sheet, instead of being left nowhere.
    const names = [...(listRef.current?.querySelectorAll<HTMLElement>('[data-list-name]') ?? [])]
    const at = rows.findIndex((member) => member.user_id === userId)
    const next = names[at + 1] ?? names[at - 1] ?? listRef.current?.closest<HTMLElement>('[data-sheet]')
    next?.focus()
    setOpenMember(null)
    onRemove(userId)
  }

  return (
    <>
      <AddMember memberIds={memberIds} onAdd={onAdd} users={users} />
      {members === undefined ? (
        <div aria-busy="true" className="flex flex-col gap-2" data-workspace-members-loading>
          <Skeleton className="h-control-lg" />
          <Skeleton className="h-control-lg" />
        </div>
      ) : rows.length === 0 ? (
        <p className="py-6 text-center t-meta text-muted-foreground" data-workspace-members-empty>{w.emptyMembers}</p>
      ) : (
        <div ref={listRef}>
          <DataList columns={MEMBER_COLUMNS} data-workspace-members label={w.membersOf(name)}>
            <DataListHead>
              <DataListColumn>{w.colMember}</DataListColumn>
              <DataListColumn>{w.colRole}</DataListColumn>
            </DataListHead>
            <DataListBody>
              {rows.map((member) => {
                const open = openMember === member.user_id
                const shown = shownName(member, member.user_id)
                return (
                  <Fragment key={member.user_id}>
                    <DataListRow data-member={member.user_id} open={open}>
                      <DataListName
                        aria-controls={open ? `${detailId}-${member.user_id}` : undefined}
                        aria-expanded={open}
                        detail={member.email}
                        leading={<InitialsAvatar className="size-6" displayName={member.display_name} email={member.email} />}
                        onClick={() => setOpenMember(open ? null : member.user_id)}
                        title={member.user_id === sessionUserId ? (
                          <>
                            {shown}
                            <span className="text-muted-foreground" data-member-self> · {t.adminUsers.you}</span>
                          </>
                        ) : shown}
                      />
                      <DataListCell className="justify-between">
                        <span className="truncate t-list-regular text-muted-foreground" data-member-role>
                          {w.roles[member.role]}
                        </span>
                        <DataListChevron />
                      </DataListCell>
                    </DataListRow>
                    {open ? (
                      <DataListDetail data-member-detail={member.user_id} id={`${detailId}-${member.user_id}`}>
                        <MemberDetail
                          // The server keeps a workspace's last owner; the
                          // same rule locks the controls here.
                          lastOwner={wouldOrphanLastOwner(rows, member.user_id, false)}
                          member={member}
                          onRemove={() => remove(member.user_id)}
                          onSetRole={(role) => onSetRole(member.user_id, role)}
                        />
                      </DataListDetail>
                    ) : null}
                  </Fragment>
                )
              })}
            </DataListBody>
          </DataList>
        </div>
      )}
    </>
  )
}

/**
 * What the open row of a member shows right under it: the role, and at the
 * end the way out of the workspace. The last owner can neither be demoted
 * nor removed, and says so in words.
 */
export function MemberDetail({
  lastOwner,
  member,
  onRemove,
  onSetRole,
}: {
  lastOwner: boolean
  member: WorkspaceMember
  onRemove: () => void
  onSetRole: (role: WorkspaceRoleValue) => void
}) {
  const { t } = useLocale()
  const w = t.adminWorkspaces
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
        <span className="flex items-center gap-2">
          <span className="t-meta text-muted-foreground">{w.colRole}</span>
          <Select
            disabled={lastOwner}
            onValueChange={(value) => onSetRole(value as WorkspaceRoleValue)}
            value={member.role}
          >
            <SelectTrigger
              aria-label={`${w.colRole}: ${shownName(member, member.user_id)}`}
              className="w-40"
              density="table"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ROLE_ORDER.map((role) => (
                <SelectItem key={role} value={role}>{w.roles[role]}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </span>
        <span className="ml-auto flex items-center gap-1" data-member-actions>
          <Button disabled={lastOwner} onClick={onRemove} size="sm" type="button" variant="ghost">
            <X />
            {t.common.remove}
          </Button>
        </span>
      </div>
      {lastOwner ? (
        <p className="t-meta text-muted-foreground" data-member-locked>{w.lastOwner}</p>
      ) : null}
    </div>
  )
}

/**
 * The search that adds a person to a workspace: it looks through the
 * accounts of the installation (not through the co-members a sharing search
 * would be narrowed to), shows who is not a member yet, and adds the chosen
 * one in the role picked beside the field.
 */
function AddMember({
  memberIds,
  onAdd,
  users,
}: {
  memberIds: ReadonlySet<string>
  onAdd: (candidate: AdminUser, role: WorkspaceRoleValue) => void
  users: AdminUser[]
}) {
  const { t } = useLocale()
  const w = t.adminWorkspaces
  const [query, setQuery] = useState('')
  const [settled, setSettled] = useState('')
  const [role, setRole] = useState<WorkspaceRoleValue>('viewer')
  const placeRef = useRef<HTMLElement>(null)

  // The matches follow the typing after a short pause, so a long list of
  // accounts is not searched on every key.
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(query), SEARCH_DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
  }, [query])

  const matches = useMemo(
    () => candidateUsers(users, memberIds, settled).slice(0, MAX_RESULTS),
    [memberIds, settled, users],
  )
  // Matches show once the pause has passed for what stands in the field.
  const searching = query.trim().length >= MIN_QUERY_LENGTH && settled.trim().length >= MIN_QUERY_LENGTH

  return (
    <section
      className="flex flex-col gap-2"
      data-workspace-add
      onKeyDown={(event) => {
        // Arrow down leads from the field into its matches.
        const target = event.target
        if (event.key !== 'ArrowDown' || !(target instanceof HTMLElement) || target.getAttribute('role') !== 'searchbox') return
        const first = placeRef.current?.querySelector<HTMLElement>('[data-list-name]')
        if (!first) return
        event.preventDefault()
        first.focus()
      }}
      ref={placeRef}
    >
      <h3 className="t-caption text-muted-foreground">{w.addMember}</h3>
      <div className="flex items-center gap-2">
        <SearchField
          bordered
          className="min-w-0 flex-1"
          clearLabel={t.common.clearSearch}
          label={w.searchMember}
          onChange={setQuery}
          placeholder={w.searchMember}
          value={query}
        />
        <Select onValueChange={(value) => setRole(value as WorkspaceRoleValue)} value={role}>
          <SelectTrigger aria-label={w.addRole} className="w-36 shrink-0" density="table">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {ROLE_ORDER.map((entry) => (
              <SelectItem key={entry} value={entry}>{w.roles[entry]}</SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {!searching ? null : matches.length === 0 ? (
        <p className="t-meta text-muted-foreground" data-workspace-add-empty>{w.searchEmpty}</p>
      ) : (
        <DataList columns={MATCH_COLUMNS} data-workspace-add-matches label={w.searchResults}>
          <DataListBody>
            {matches.map((candidate) => {
              const shown = shownName(candidate, candidate.id)
              return (
                <DataListRow data-candidate={candidate.id} key={candidate.id}>
                  <DataListName
                    aria-label={w.addPerson(shown)}
                    detail={candidate.email}
                    leading={<InitialsAvatar className="size-6" displayName={candidate.display_name} email={candidate.email} />}
                    onClick={() => {
                      // The match is about to go: the keyboard returns to
                      // the field, ready for the next person.
                      placeRef.current?.querySelector<HTMLElement>('[role="searchbox"]')?.focus()
                      onAdd(candidate, role)
                      setQuery('')
                    }}
                    title={shown}
                  />
                  <DataListCell>
                    <Plus aria-hidden className="icon-sm text-muted-foreground" />
                  </DataListCell>
                </DataListRow>
              )
            })}
          </DataListBody>
        </DataList>
      )}
    </section>
  )
}

/** The dialog that names a workspace: a new one, or one that is renamed. */
function NameDialog({
  description,
  initial,
  onClose,
  onSubmit,
  returnFocusTarget,
  submitLabel,
  title,
}: {
  description: ReactNode
  initial: string
  onClose: () => void
  onSubmit: (name: string) => void
  returnFocusTarget: HTMLElement | null | undefined
  submitLabel: string
  title: string
}) {
  const { t } = useLocale()
  const w = t.adminWorkspaces
  const [value, setValue] = useState(initial)
  const fieldRef = useRef<HTMLInputElement>(null)
  const name = value.trim()
  const ready = name !== '' && name !== initial
  return (
    <Dialog
      closeLabel={t.common.close}
      description={description}
      footer={(
        <>
          <Button onClick={onClose} type="button" variant="ghost">{t.common.cancel}</Button>
          <Button data-workspace-name-submit disabled={!ready} onClick={() => onSubmit(name)} type="button">
            {submitLabel}
          </Button>
        </>
      )}
      initialFocusRef={fieldRef}
      onClose={onClose}
      open
      returnFocusTarget={returnFocusTarget}
      title={title}
    >
      <form
        onSubmit={(event) => {
          event.preventDefault()
          if (ready) onSubmit(name)
        }}
      >
        <Input
          aria-label={w.nameField}
          onChange={(event) => setValue(event.target.value)}
          placeholder={w.nameField}
          ref={fieldRef}
          value={value}
        />
      </form>
    </Dialog>
  )
}
