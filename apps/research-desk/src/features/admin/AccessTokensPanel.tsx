import { type FormEvent, Fragment, useId, useReducer, useState } from 'react'

import { AlertTriangle, Check, Copy, KeyRound, Plus, Trash2 } from '@/components/icons'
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
import { IconTile } from '@/components/ui/icon-tile'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { SectionIntro, SectionNotice } from '@/components/ui/settings-list'
import { useLocale } from '@/i18n/LocaleProvider'
import { patRevealReducer } from './adminModel'
import type { usePatTokens } from './usePatTokens'
import { copyTextToClipboard } from '@/lib/clipboard'
import { intlLocale } from '@/lib/time'

function formatDate(seconds: number | null, locale: string): string | null {
  if (seconds == null) return null
  return new Date(seconds * 1000).toLocaleDateString(intlLocale(locale), {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
  })
}

/** The columns of the list: a narrow place shows the token and when it
 * runs out, one with room what it may do as well, a wide one when it was
 * last used too. */
const COLUMNS = {
  narrow: 'minmax(0, 1fr) auto',
  roomy: 'minmax(0, 1.2fr) minmax(0, 1.4fr) 10rem',
  wide: 'minmax(0, 1.2fr) minmax(0, 1.6fr) 9rem 10rem',
}

/**
 * A person's own access tokens as a list: the name, what the token may do,
 * when it was last used and when it runs out. A token is a few facts, so
 * its row opens in place: right under it stand the facts the row has no
 * room for and the way to revoke it.
 */
export function AccessTokensPanel({
  tokens: pat,
}: {
  tokens: ReturnType<typeof usePatTokens>
}) {
  const { locale, t } = useLocale()
  const a = t.adminTokens
  const { createToken, revokeToken, state } = pat
  const [createOpen, setCreateOpen] = useState(false)
  const [openId, setOpenId] = useState<string | null>(null)
  const [revokeTarget, setRevokeTarget] = useState<{ id: string; name: string } | null>(null)
  const [reveal, dispatchReveal] = useReducer(patRevealReducer, { phase: 'idle' })
  const [copied, setCopied] = useState(false)
  const detailId = useId()

  return (
    <div className="flex min-w-0 flex-col gap-4" data-access-tokens>
      <SectionIntro
        action={(
          <Button onClick={() => setCreateOpen(true)} type="button">
            <Plus />
            {a.createButton}
          </Button>
        )}
      >
        {a.description}
      </SectionIntro>

      {state.mutationError ? <SectionNotice>{a.mutationFailed}</SectionNotice> : null}

      {/* The rows stay while a refresh fails, so the failure needs a voice
          of its own — otherwise the list looks current and is not. */}
      {state.status === 'error' ? (
        <SectionNotice>{t.adminTokens.loadFailed}</SectionNotice>
      ) : null}

      {/* First load only: a refresh after a mutation must not swap a
          filled list for a skeleton, or the page collapses and the
          scroll position is lost. */}
      {state.status === 'loading' && state.tokens.length === 0 ? (
        <div aria-busy="true" className="flex flex-col gap-2" data-access-tokens-loading>
          <Skeleton className="h-control-lg" />
          <Skeleton className="h-control-lg" />
        </div>
      ) : state.tokens.length === 0 ? (
        <p className="py-6 text-center t-meta text-muted-foreground" data-access-tokens-empty>{a.empty}</p>
      ) : (
        <DataList columns={COLUMNS} data-access-tokens-list label={a.title}>
          <DataListHead>
            <DataListColumn>{a.colName}</DataListColumn>
            <DataListColumn from="roomy">{a.colScopes}</DataListColumn>
            <DataListColumn from="wide">{a.colLastUsed}</DataListColumn>
            <DataListColumn>{a.colExpires}</DataListColumn>
          </DataListHead>
          <DataListBody>
            {state.tokens.map((token) => {
              const open = openId === token.token_id
              const scopes = token.scopes.length === 0
                ? <span className="truncate t-list-regular">{a.scopesAll}</span>
                : <span className="truncate t-mono">{token.scopes.join(', ')}</span>
              const lastUsed = formatDate(token.last_used_at, locale) ?? a.neverUsed
              return (
                <Fragment key={token.token_id}>
                  <DataListRow data-token={token.token_id} open={open}>
                    <DataListName
                      aria-controls={open ? `${detailId}-${token.token_id}` : undefined}
                      aria-expanded={open}
                      leading={<IconTile icon={KeyRound} size="sm" tone="quiet" />}
                      onClick={() => setOpenId(open ? null : token.token_id)}
                      title={token.name}
                    />
                    <DataListCell className="text-muted-foreground" from="roomy">{scopes}</DataListCell>
                    <DataListCell className="t-list-regular tabular-nums text-muted-foreground" from="wide">
                      {lastUsed}
                    </DataListCell>
                    <DataListCell className="justify-between">
                      <span className="t-list-regular tabular-nums text-muted-foreground" data-token-expires>
                        {formatDate(token.expires_at, locale) ?? a.noExpiry}
                      </span>
                      <DataListChevron />
                    </DataListCell>
                  </DataListRow>
                  {open ? (
                    <DataListDetail data-token-detail={token.token_id} id={`${detailId}-${token.token_id}`}>
                      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
                        <DataListFact data-token-fact="scopes" label={a.colScopes} until="roomy">{scopes}</DataListFact>
                        <DataListFact data-token-fact="created" label={a.colCreated}>
                          <span className="tabular-nums">{formatDate(token.created_at, locale)}</span>
                        </DataListFact>
                        <DataListFact data-token-fact="last-used" label={a.colLastUsed} until="wide">
                          <span className="tabular-nums">{lastUsed}</span>
                        </DataListFact>
                        <span className="ml-auto flex items-center gap-1">
                          <Button
                            data-token-revoke
                            onClick={() => setRevokeTarget({ id: token.token_id, name: token.name })}
                            size="sm"
                            type="button"
                            variant="ghost"
                          >
                            <Trash2 />
                            {a.revoke}
                          </Button>
                        </span>
                      </div>
                    </DataListDetail>
                  ) : null}
                </Fragment>
              )
            })}
          </DataListBody>
        </DataList>
      )}

      {createOpen ? (
        <CreateTokenDialog
          createToken={createToken}
          onClose={() => setCreateOpen(false)}
          onCreated={(name, token, tokenId) => {
            setCreateOpen(false)
            setCopied(false)
            dispatchReveal({ name, token, tokenId, type: 'reveal' })
          }}
        />
      ) : null}

      {reveal.phase === 'revealed' ? (
        <Dialog
          closeLabel={t.adminTokens.done}
          description={reveal.name}
          dismissable={false}
          footer={
            <Button onClick={() => dispatchReveal({ type: 'dismiss' })} size="sm">
              {t.adminTokens.done}
            </Button>
          }
          onClose={() => dispatchReveal({ type: 'dismiss' })}
          open
          title={t.adminTokens.createdTitle}
        >
          <div className="rounded-md border border-warning/25 bg-warning/10 p-3">
            <p className="t-label text-foreground">{t.adminTokens.createdHint}</p>
            <div className="mt-2 flex items-center gap-2">
              <code className="t-mono flex-1 select-all break-all rounded bg-background px-2 py-1.5 text-foreground">
                {reveal.token}
              </code>
              <Button
                className="shrink-0 gap-1.5"
                onClick={() => {
                  void copyTextToClipboard(reveal.token)
                  setCopied(true)
                }}
                size="sm"
                variant="outline"
              >
                {copied ? <Check className="size-4" /> : <Copy className="size-4" />}
                {copied ? t.common.copied : t.adminTokens.copyToken}
              </Button>
            </div>
          </div>
        </Dialog>
      ) : null}

      {revokeTarget ? (
        <Dialog
          closeLabel={t.common.cancel}
          description={t.adminTokens.revokeHint(revokeTarget.name)}
          footer={
            <>
              <Button onClick={() => setRevokeTarget(null)} size="sm" variant="ghost">
                {t.common.cancel}
              </Button>
              <Button
                onClick={() => {
                  void revokeToken(revokeTarget.id)
                  setRevokeTarget(null)
                }}
                size="sm"
                variant="destructive"
              >
                {t.adminTokens.confirmRevoke}
              </Button>
            </>
          }
          onClose={() => setRevokeTarget(null)}
          open
          title={t.adminTokens.revokeTitle}
        >
          <p className="t-body text-muted-foreground">
            {t.adminTokens.revokeHint(revokeTarget.name)}
          </p>
        </Dialog>
      ) : null}
    </div>
  )
}

function CreateTokenDialog({
  createToken,
  onClose,
  onCreated,
}: {
  createToken: ReturnType<typeof usePatTokens>['createToken']
  onClose: () => void
  onCreated: (name: string, token: string, tokenId: string) => void
}) {
  const { t } = useLocale()
  const [name, setName] = useState('')
  const [expiryDays, setExpiryDays] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError(null)
    setSubmitting(true)
    try {
      const days = expiryDays.trim() ? Number(expiryDays) : undefined
      const { token, tokenId } = await createToken({
        name: name.trim(),
        expiresInDays: days && days > 0 ? days : undefined,
      })
      onCreated(name.trim(), token, tokenId)
    } catch {
      setError(t.adminTokens.createFailed)
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      closeLabel={t.common.cancel}
      onClose={onClose}
      open
      title={t.adminTokens.createTitle}
    >
      <form className="space-y-4" onSubmit={handleSubmit}>
        <div>
          <label className="t-label mb-1.5 block text-foreground" htmlFor="pat-name">
            {t.adminTokens.nameLabel}
          </label>
          <Input
            autoFocus
            id="pat-name"
            onChange={(event) => setName(event.target.value)}
            placeholder={t.adminTokens.namePlaceholder}
            value={name}
          />
        </div>
        <div>
          <label className="t-label mb-1.5 block text-foreground" htmlFor="pat-expiry">
            {t.adminTokens.expiryLabel}
          </label>
          <Input
            id="pat-expiry"
            inputMode="numeric"
            onChange={(event) =>
              setExpiryDays(event.target.value.replace(/[^0-9]/g, ''))
            }
            placeholder={t.adminTokens.expiryPlaceholder}
            value={expiryDays}
          />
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
            disabled={!name.trim() || submitting}
            size="sm"
            type="submit"
          >
            {submitting ? t.adminTokens.creating : t.adminTokens.createSubmit}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
