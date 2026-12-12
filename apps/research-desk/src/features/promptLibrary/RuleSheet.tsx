import { useEffect, useId, useRef, useState } from 'react'

import { BookOpen, Check, Copy, MoreHorizontal, Paperclip, PenLine, Search, Trash2, Users, X } from '@/components/icons'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { Segmented } from '@/components/ui/segmented'
import { SheetBand, SheetBody, SheetFoot, SheetHead, SheetTitle } from '@/components/ui/sheet'
import { Textarea } from '@/components/ui/textarea'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { chatRuleCategories } from '@/features/project/chatRules'
import { contextPackPlaceholder } from '@/features/project/chatRuleRendering'
import { chatContextRefKey } from '@/features/project/selectors'
import { TextImproveButton, TextImproveFieldLayer } from '@/features/textImprove'
import { normalizeRuleLabel } from './ruleLabels'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { State } from '@/components/ui/state'
import { SheetField, SwitchRow } from './sheetParts'
import { ruleCallName, templateKind } from './templates'
import { ruleUsage, type RuleEditor } from './useRuleEditor'
import { intlLocale } from '@/lib/time'
import { fill } from '@/i18n/fill'

/** How many files a context pack lists for choosing before the search narrows them. */
const CONTEXT_PICKER_LIMIT = 8
/** How long the button says that the call name was copied. */
const COPIED_FOR_MS = 1_600

type RuleSheetProps = {
  /** Why the Agent Desk does not take this rule as it stands; null when it does. */
  agentDeskBlock: string | null
  editor: RuleEditor
  onClose: () => void
  /** Asks before it deletes. */
  onDelete: () => void
  onDuplicate: () => void
  onPreview: () => void
  onShare?: () => void
  reduceMotion: boolean
  textImproveEnabled: boolean
  /** The id of the sheet's title, which names the sheet. */
  titleId: string
}

/**
 * The sheet of a rule: its title, how it is called, its kind, its text and
 * where it counts. A rule shared for reading shows the same without taking a
 * change.
 */
export function RuleSheet({
  agentDeskBlock,
  editor,
  onClose,
  onDelete,
  onDuplicate,
  onPreview,
  onShare,
  reduceMotion,
  textImproveEnabled,
  titleId,
}: RuleSheetProps) {
  const { locale, t } = useLocale()
  const p = t.promptLibrary
  const ids = useId()
  const { draft, readOnly, selectedRule } = editor
  const kind = templateKind(draft.category)
  const stored = selectedRule !== null
  const title = selectedRule?.title ?? (draft.title.trim() || `${p.newTemplate}: ${kind.label(t)}`)
  const callName = ruleCallName(normalizeRuleLabel(draft.label) || p.labelPlaceholder)

  // A rule that has no call name yet asks for one at once; a stored one
  // shows it and offers to change it.
  const [naming, setNaming] = useState(draft.label === '')
  const [copied, setCopied] = useState(false)
  const [saved, setSaved] = useState(false)
  const labelRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (!copied) return undefined
    const timer = window.setTimeout(() => setCopied(false), COPIED_FOR_MS)
    return () => window.clearTimeout(timer)
  }, [copied])
  useEffect(() => {
    if (!saved) return undefined
    const timer = window.setTimeout(() => setSaved(false), COPIED_FOR_MS)
    return () => window.clearTimeout(timer)
  }, [saved])

  const copyCallName = async () => {
    try {
      await navigator.clipboard.writeText(callName)
      setCopied(true)
    } catch {
      // Without the clipboard the name stays readable and selectable.
    }
  }
  // Nothing to save, or a save on its way: the button says so and keeps the
  // focus it may have, instead of dropping it by being disabled.
  const idle = (!draft.isDirty && stored) || editor.isSaving
  const save = async () => {
    if (idle) return
    if (await editor.save()) {
      setSaved(true)
      setNaming(false)
    }
  }

  const selectedKeys = new Set(draft.linkedContextRefs.map(chatContextRefKey))
  const needle = editor.contextQuery.trim().toLowerCase()
  const offered = editor.contextOptions
    .filter((option) => !selectedKeys.has(chatContextRefKey(option.ref)))
    .filter((option) => !needle || `${option.label} ${option.title}`.toLowerCase().includes(needle))
  const band = editor.sourceUnavailable
    ? { text: p.sourceUnavailable, title: p.sourceUnavailableTitle }
    : editor.permissionDowngraded
      ? { text: p.permissionDowngradedHint, title: p.permissionDowngraded }
      : editor.remoteConflict
        ? { text: p.syncConflict, title: p.remoteConflict }
        : null

  return (
    <>
      <SheetHead backLabel={t.common.back} closeLabel={t.common.close} onClose={onClose}>
        <SheetTitle id={titleId}>{title}</SheetTitle>
        {onShare ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button aria-label={t.sharing.share} onClick={onShare} size="icon" type="button" variant="ghost">
                <Users />
              </Button>
            </TooltipTrigger>
            <TooltipContent>{t.sharing.share}</TooltipContent>
          </Tooltip>
        ) : null}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button aria-label={p.more} data-template-more size="icon" type="button" variant="ghost">
              <MoreHorizontal />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={onDuplicate}>
              <Copy aria-hidden className="text-muted-foreground" />
              {p.duplicate}
            </DropdownMenuItem>
            {draft.category === 'context' ? (
              <DropdownMenuItem onSelect={onPreview}>
                <BookOpen aria-hidden className="text-muted-foreground" />
                {p.openPreview}
              </DropdownMenuItem>
            ) : null}
            <DropdownMenuSeparator />
            <DropdownMenuItem disabled={!editor.canDelete} onSelect={onDelete}>
              <Trash2 aria-hidden className="text-muted-foreground" />
              {t.common.delete}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SheetHead>

      <SheetBody className="flex flex-col gap-4">
        {band ? (
          <SheetBand
            actions={(
              <>
                <Button onClick={editor.keepAsCopy} size="sm" type="button" variant="outline">{p.keepAsCopy}</Button>
                <Button onClick={editor.discard} size="sm" type="button" variant="ghost">{p.discardDraft}</Button>
              </>
            )}
            title={band.title}
          >
            {band.text}
          </SheetBand>
        ) : null}
        {selectedRule?.access?.mode === 'shared' ? (
          <p className="flex items-center gap-1.5 t-meta text-muted-foreground" data-template-shared>
            <Users aria-hidden className="icon-xs shrink-0" />
            {p.shared}
            {' · '}
            {selectedRule.access.permission === 'edit' ? t.sharing.sharedCanEdit : t.sharing.sharedViewOnly}
          </p>
        ) : null}

        <SheetField htmlFor={`${ids}-title`} label={p.titleLabel}>
          <Input
            disabled={readOnly}
            id={`${ids}-title`}
            onChange={(event) => editor.update({ title: event.target.value })}
            placeholder={p.titlePlaceholder}
            value={draft.title}
          />
        </SheetField>

        <SheetField hint={naming ? p.labelHint : undefined} htmlFor={naming ? `${ids}-label` : undefined} label={p.labelLabel}>
          {naming ? (
            <div className="flex items-center gap-2">
              <div className="inqtrix-prefixed-field flex-1">
                <span aria-hidden className="t-mono text-muted-foreground">@rules:</span>
                <input
                  autoComplete="off"
                  className="t-mono min-w-0 flex-1 border-0 bg-transparent text-foreground outline-none placeholder:text-muted-foreground"
                  disabled={readOnly}
                  id={`${ids}-label`}
                  maxLength={48}
                  onChange={(event) => editor.update({ label: normalizeRuleLabel(event.target.value) })}
                  placeholder={p.labelPlaceholder}
                  ref={labelRef}
                  value={draft.label}
                />
              </div>
              {stored ? (
                <Button onClick={() => setNaming(false)} size="sm" type="button" variant="ghost">{p.callNameDone}</Button>
              ) : null}
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-1">
              <code className="inqtrix-call-name t-mono" data-template-call-name>{callName}</code>
              <Button className="ml-1" onClick={() => void copyCallName()} size="sm" type="button" variant="ghost">
                {copied ? <Check /> : <Copy />}
                {copied ? t.common.copied : p.copyCallName}
              </Button>
              {readOnly ? null : (
                <Button
                  onClick={() => {
                    setNaming(true)
                    window.requestAnimationFrame(() => labelRef.current?.focus())
                  }}
                  size="sm"
                  type="button"
                  variant="ghost"
                >
                  <PenLine />
                  {p.changeCallName}
                </Button>
              )}
            </div>
          )}
        </SheetField>

        <SheetField hint={ruleUsage(draft, t)} label={p.categoryLabel}>
          {readOnly ? (
            <p className="t-list-regular text-foreground">{kind.label(t)}</p>
          ) : (
            <Segmented
              className="self-start"
              label={p.categoryLabel}
              onChange={(category) => editor.update({ category })}
              options={chatRuleCategories.map((category) => ({
                icon: templateKind(category).icon,
                label: templateKind(category).label(t),
                value: category,
              }))}
              value={draft.category}
            />
          )}
        </SheetField>

        <SheetField
          hint={editor.improveError ? <span className="text-warning">{editor.improveError}</span> : undefined}
          htmlFor={`${ids}-text`}
          label={p.promptLabel}
        >
          <div className="relative min-w-0">
            <Textarea
              kind="prompt"
              disabled={readOnly}
              id={`${ids}-text`}
              onChange={(event) => editor.update({ contentMarkdown: event.target.value })}
              placeholder={draft.category === 'context'
                ? fill(p.contextPromptPlaceholder, { placeholder: contextPackPlaceholder })
                : p.promptPlaceholder}
              value={draft.contentMarkdown}
            />
            <TextImproveFieldLayer
              labels={{
                accept: t.textImprove.accept,
                changes: t.textImprove.changes,
                noChanges: t.textImprove.noChanges,
                reject: t.textImprove.reject,
                title: t.textImprove.title,
                warnings: t.textImprove.warnings,
              }}
              onAccept={editor.acceptImprovement}
              onReject={editor.improvement.clearProposal}
              proposal={editor.improvement.proposal}
              reduceMotion={reduceMotion}
            />
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="t-meta tabular-nums text-muted-foreground" data-template-count>
              {countLabel(
                draft.contentMarkdown.length,
                p.charCountOne,
                p.charCount,
                draft.contentMarkdown.length.toLocaleString(intlLocale(locale)),
              )}
            </span>
            <span className="flex items-center gap-1 t-meta text-muted-foreground">
              {t.textImprove.improve}
              <TextImproveButton
                disabled={readOnly || !draft.contentMarkdown.trim() || !textImproveEnabled}
                isLoading={editor.improvement.isImproving}
                label={t.textImprove.improve}
                loadingLabel={t.textImprove.improving}
                onClick={() => void editor.improve()}
                reduceMotion={reduceMotion}
              />
            </span>
          </div>
        </SheetField>

        {draft.category === 'context' ? (
          <SheetField
            hint={fill(p.contextPlaceholderHint, { placeholder: contextPackPlaceholder })}
            label={p.contextLabel}
            trailing={<span className="t-meta tabular-nums text-muted-foreground">{draft.linkedContextRefs.length}</span>}
          >
            {editor.contextChips.length > 0 ? (
              <ul className="flex flex-col" data-template-files>
                {editor.contextChips.map((chip) => (
                  <li className="flex min-w-0 items-center gap-2 py-1" key={chatContextRefKey(chip.ref)}>
                    <Paperclip aria-hidden className="icon-sm shrink-0 text-muted-foreground" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate t-list-regular text-foreground">{chip.label}</span>
                      <span className="block truncate t-meta text-muted-foreground">{chip.title}</span>
                    </span>
                    {readOnly ? null : (
                      <Button
                        aria-label={`${t.common.remove}: ${chip.label}`}
                        onClick={() => editor.toggleContextRef(chip.ref)}
                        size="icon"
                        type="button"
                        variant="ghost"
                      >
                        <X />
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="t-meta text-muted-foreground">{p.noContextSelected}</p>
            )}
            {readOnly ? null : (
              <>
                <div className="inqtrix-prefixed-field">
                  <Search aria-hidden className="icon-sm shrink-0 text-muted-foreground" />
                  <input
                    aria-label={p.contextSearchPlaceholder}
                    className="t-list-regular min-w-0 flex-1 border-0 bg-transparent text-foreground outline-none placeholder:text-muted-foreground"
                    onChange={(event) => editor.setContextQuery(event.target.value)}
                    placeholder={p.contextSearchPlaceholder}
                    value={editor.contextQuery}
                  />
                </div>
                <ul className="flex flex-col" data-template-file-options>
                  {offered.slice(0, CONTEXT_PICKER_LIMIT).map((option) => {
                    const Icon = option.icon
                    return (
                      <li key={option.key}>
                        <button
                          className="inqtrix-pick-row"
                          onClick={() => editor.toggleContextRef(option.ref)}
                          type="button"
                        >
                          <Icon aria-hidden className="icon-sm shrink-0 text-muted-foreground" />
                          <span className="min-w-0 flex-1">
                            <span className="block truncate t-list-regular text-foreground">{option.label}</span>
                            <span className="block truncate t-meta text-muted-foreground">{option.title}</span>
                          </span>
                        </button>
                      </li>
                    )
                  })}
                </ul>
                {editor.contextOptions.length === 0 ? (
                  <p className="t-meta text-muted-foreground">{p.noContextFiles}</p>
                ) : offered.length === 0 && needle ? (
                  <p className="t-meta text-muted-foreground">{p.noContextMatches}</p>
                ) : offered.length > CONTEXT_PICKER_LIMIT ? (
                  <p className="t-meta text-muted-foreground">
                    {fill(p.contextResultsLimited, { count: String(CONTEXT_PICKER_LIMIT) })}
                  </p>
                ) : null}
              </>
            )}
          </SheetField>
        ) : null}

        <SheetField label={p.availableIn}>
          <div className="flex flex-col divide-y divide-border/70" data-template-available>
            <SwitchRow
              checked={draft.agentDesk}
              description={p.agentDeskHint}
              disabled={readOnly}
              note={draft.agentDesk ? agentDeskBlock : null}
              onChange={(agentDesk) => editor.update({ agentDesk })}
              title={p.agentDesk}
            />
            <SwitchRow
              checked={draft.editor}
              description={p.editorHint}
              disabled={readOnly}
              onChange={(inEditor) => editor.update({ editor: inEditor })}
              title={p.editorVisible}
            />
          </div>
        </SheetField>

        {draft.error ? <p className="t-meta text-warning" data-template-error role="alert">{draft.error}</p> : null}
      </SheetBody>

      <SheetFoot>
        <State size="meta" tone={draft.isDirty ? 'attention' : stored ? 'done' : undefined}>
          {draft.isDirty ? p.unsaved : stored ? p.saved : p.notSavedYet}
        </State>
        <Button
          className="ml-auto"
          data-template-save
          aria-disabled={idle || undefined}
          disabled={readOnly || !editor.canSave}
          onClick={() => void save()}
          type="button"
        >
          {saved ? <Check /> : null}
          {t.common.save}
        </Button>
      </SheetFoot>
    </>
  )
}
