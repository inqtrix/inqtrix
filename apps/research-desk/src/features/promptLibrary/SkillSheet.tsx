import { useEffect, useId, useRef, useState, type ReactNode, type Ref } from 'react'

import { Check, Copy, Download, MoreHorizontal, PenLine, Plus, Trash2, Users, X } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Chip } from '@/components/ui/chip'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Fold } from '@/components/ui/fold'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { SheetBand, SheetBody, SheetFoot, SheetHead, SheetTitle } from '@/components/ui/sheet'
import { Textarea } from '@/components/ui/textarea'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import {
  MAX_POINT_OPTIONS,
  MAX_SKILL_POINTS,
  canChangeOwnerSettings,
  emptySkillPoint,
  lastEditorNote,
  type SkillInfo,
  type SkillPayload,
} from '@/features/skills/skillLibrary'
import { operationName, skillToolOptions, useOperationDescriptors } from '@/features/agent'
import { TextImproveButton, TextImproveFieldLayer } from '@/features/textImprove'
import { useLocale } from '@/i18n/LocaleProvider'
import { State } from '@/components/ui/state'
import { SheetField, SwitchRow } from './sheetParts'
import { skillCallName } from './templates'
import type { SkillEditor } from './useSkillEditor'
import { fill } from '@/i18n/fill'

/** A list of choices cannot hold the empty value; this stands for it. */
const UNSET = 'unset'
/** How long the save button shows that it worked. */
const SAVED_FOR_MS = 1_600

type Choice = { label: string; value: string }

/** One choice out of a few, as a list that opens; the empty value of the
 * record is a choice like the others. */
function ChoiceField({
  choices,
  disabled,
  hint,
  id,
  label,
  onChange,
  value,
}: {
  choices: Choice[]
  disabled: boolean
  hint?: string
  id: string
  label: string
  onChange: (value: string) => void
  value: string
}) {
  return (
    <SheetField hint={hint} htmlFor={id} label={label}>
      <Select
        disabled={disabled}
        onValueChange={(next) => onChange(next === UNSET ? '' : next)}
        value={value === '' ? UNSET : value}
      >
        <SelectTrigger id={id}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {choices.map((choice) => (
            <SelectItem key={choice.value || UNSET} value={choice.value || UNSET}>{choice.label}</SelectItem>
          ))}
        </SelectContent>
      </Select>
    </SheetField>
  )
}

/**
 * The field that says who may activate the skill. Only the owner decides
 * that: for a skill shared with the reader the choice is locked whatever
 * the edit permission says, and the hint names the reason. The server
 * refuses the change as well; this keeps the form from offering it.
 */
export function SkillInvocationField({
  editable,
  id,
  onChange,
  skill,
  value,
}: {
  editable: boolean
  id: string
  onChange: (invocation: SkillPayload['invocation']) => void
  /** The stored skill behind the draft; null while a new one is drafted. */
  skill: SkillInfo | null
  value: SkillPayload['invocation']
}) {
  const { t } = useLocale()
  const s = t.skills
  const ownerOnly = !canChangeOwnerSettings(skill)
  return (
    <ChoiceField
      choices={[
        { label: s.invocationUserOnly, value: 'user_only' },
        { label: s.invocationModelAllowed, value: 'model_allowed' },
      ]}
      disabled={!editable || ownerOnly}
      hint={ownerOnly ? s.fieldInvocationOwnerOnlyHint : s.fieldInvocationHint}
      id={id}
      label={s.fieldInvocation}
      onChange={(next) => onChange(next as SkillPayload['invocation'])}
      value={value}
    />
  )
}

/** The two values of a skill's approvals the server keeps: the mode decides, or every approval is
 * asked in every mode. */
export function skillApprovalChoices(s: { requiresPlanAuto: string; requiresPlanAlways: string }): Choice[] {
  return [
    { label: s.requiresPlanAuto, value: 'auto' },
    { label: s.requiresPlanAlways, value: 'always' },
  ]
}

/** Whether the skill's runs ask every approval even where the mode would not: the owner's choice,
 * locked like the activation for someone who edits a shared skill. */
export function SkillPlanField({
  editable,
  id,
  onChange,
  skill,
  value,
}: {
  editable: boolean
  id: string
  onChange: (plan: SkillPayload['requires_plan']) => void
  skill: SkillInfo | null
  value: SkillPayload['requires_plan']
}) {
  const { t } = useLocale()
  const s = t.skills
  const ownerOnly = !canChangeOwnerSettings(skill)
  return (
    <ChoiceField
      choices={skillApprovalChoices(s)}
      disabled={!editable || ownerOnly}
      hint={ownerOnly ? s.fieldRequiresPlanOwnerOnlyHint : s.fieldRequiresPlanHint}
      id={id}
      label={s.fieldRequiresPlan}
      onChange={(plan) => onChange(plan as SkillPayload['requires_plan'])}
      value={value}
    />
  )
}

/** The tools the run of the skill may use, as chips: the owner's choice,
 * locked like the activation for someone who edits a shared skill. A chip
 * switched on goes to the end; the stored order stays as it is. */
export function SkillToolsField({
  editable,
  onChange,
  skill,
  value,
}: {
  editable: boolean
  onChange: (tools: string[]) => void
  skill: SkillInfo | null
  value: readonly string[]
}) {
  const { t } = useLocale()
  const s = t.skills
  const ownerOnly = !canChangeOwnerSettings(skill)
  // The tools the server lets a skill name, in the order it published them,
  // then any the skill stores beyond them: a stored tool stays visible and
  // can be switched off even before the descriptors arrive.
  const published = skillToolOptions(useOperationDescriptors()).map(({ tool }) => tool)
  const options = [...published, ...value.filter((tool) => !published.includes(tool))]
  return (
    <SheetField hint={ownerOnly ? s.fieldAllowedToolsOwnerOnlyHint : s.fieldAllowedToolsHint} label={s.fieldAllowedTools}>
      <div className="flex flex-wrap gap-1.5" data-skill-tools>
        {options.map((toolName) => {
          const active = value.includes(toolName)
          return (
            <Chip
              active={active}
              className="disabled:pointer-events-none disabled:opacity-50"
              disabled={!editable || ownerOnly}
              key={toolName}
              onClick={() => onChange(active ? value.filter((item) => item !== toolName) : [...value, toolName])}
            >
              {operationName(toolName, t)}
            </Chip>
          )
        })}
      </div>
    </SheetField>
  )
}

/** The mark of a skill in the library when its owner did not save the
 * version in force. Like the card's other marks its words are quiet; the
 * pen alone carries the colour of attention, which on a card's ground is
 * too light for small text. */
export function SkillLastEditorBadge({ skill }: { skill: SkillInfo }) {
  const { t } = useLocale()
  const note = lastEditorNote(skill, t.skills)
  if (!note) return null
  return (
    <span className="flex shrink-0 items-center gap-1 t-meta text-muted-foreground" data-skill-last-editor={skill.last_editor}>
      <PenLine aria-hidden className="icon-xs text-warning" />
      {note}
    </span>
  )
}

/**
 * What the owner should know of a version someone else saved, or whose
 * editor is not recorded: the model does not load it on its own until the
 * owner adopts it, and every save by the owner adopts it. The server names
 * the last editor only to the owner. While a newer version waits on the
 * server, the fields still show the one before it: the notice, which speaks
 * of the newer one, waits until it is loaded.
 */
export function SkillLastEditorNotice({
  actions,
  skill,
  waiting = false,
}: {
  actions?: ReactNode
  skill: SkillInfo | null
  waiting?: boolean
}) {
  const { t } = useLocale()
  const s = t.skills
  const note = skill ? lastEditorNote(skill, s) : null
  if (!skill || !note || waiting) return null
  const other = skill.last_editor === 'other_user'
  return (
    <SheetBand actions={actions} data-skill-last-editor={skill.last_editor} title={note}>
      <p>{other ? s.lastEditorOtherNotice : s.lastEditorUnknownNotice}</p>
      {skill.invocation === 'model_allowed' ? <p>{s.lastEditorModelWaits}</p> : null}
      {other ? <p>{s.lastEditorAgentTold}</p> : null}
      <p>{s.lastEditorReview(s.fieldRequiresPlan, s.fieldAllowedTools)}</p>
    </SheetBand>
  )
}

/** Adopts a version someone else saved: the owner saves it unchanged, with
 * the revision it was opened with. Offered while nothing is typed; a typed
 * change is adopted by saving it. */
export function SkillAdoptButton({
  dirty,
  disabled,
  onAdopt,
  ref,
  skill,
}: {
  dirty: boolean
  /** Locked while the server holds a newer version not loaded yet. */
  disabled: boolean
  onAdopt: () => void
  ref?: Ref<HTMLButtonElement>
  skill: SkillInfo | null
}) {
  const { t } = useLocale()
  if (!skill || dirty || !lastEditorNote(skill, t.skills)) return null
  return (
    <Button data-skill-adopt disabled={disabled} onClick={onAdopt} ref={ref} size="sm" type="button" variant="outline">
      {t.skills.adoptVersion}
    </Button>
  )
}

type SkillSheetProps = {
  editor: SkillEditor
  onClose: () => void
  /** Asks before it deletes. */
  onDelete: () => void
  onDuplicate: () => void
  onShare?: () => void
  reduceMotion: boolean
  textImproveEnabled: boolean
  /** The id of the sheet's title, which names the sheet. */
  titleId: string
}

/**
 * The sheet of a skill, in parts that fold: what it is for, its
 * instructions, the questions it asks, its result and tools, and how it is
 * called.
 */
export function SkillSheet({
  editor,
  onClose,
  onDelete,
  onDuplicate,
  onShare,
  reduceMotion,
  textImproveEnabled,
  titleId,
}: SkillSheetProps) {
  const { t } = useLocale()
  const s = t.skills
  const p = t.promptLibrary
  const ids = useId()
  const { draft, editable, points, selected } = editor
  const payload = draft.payload
  const stored = selected !== null
  const title = selected?.title || payload.title.trim() || `${p.newTemplate}: ${p.kindSkill}`
  const [saved, setSaved] = useState(false)
  useEffect(() => {
    if (!saved) return undefined
    const timer = window.setTimeout(() => setSaved(false), SAVED_FOR_MS)
    return () => window.clearTimeout(timer)
  }, [saved])
  // Nothing to save: the button says so and keeps the focus it may have.
  const idle = !draft.dirty
  const save = async () => {
    if (idle) return
    if (await editor.save()) setSaved(true)
  }
  // The buttons of the band go with it once they have done their work: the
  // focus goes on to the next step, loaded to adopting, adopted to the
  // sheet's title, instead of falling back to the page.
  const titleRef = useRef<HTMLHeadingElement>(null)
  const adoptRef = useRef<HTMLButtonElement>(null)
  const [focusNext, setFocusNext] = useState<'adopt' | 'title' | null>(null)
  useEffect(() => {
    if (focusNext === null) return
    const adoptButton = adoptRef.current
    ;(focusNext === 'adopt' && adoptButton && !adoptButton.disabled ? adoptButton : titleRef.current)?.focus()
    setFocusNext(null)
  }, [focusNext])
  const loadNewer = () => {
    editor.loadNewer()
    setFocusNext('adopt')
  }
  // Adopting saves the version unchanged, so it does not wait for a change.
  const adopt = async () => {
    if (!(await editor.save())) return
    setSaved(true)
    setFocusNext('title')
  }
  const draftActions = (
    <>
      <Button onClick={editor.keepAsCopy} size="sm" type="button" variant="outline">{s.keepAsCopy}</Button>
      <Button onClick={editor.discard} size="sm" type="button" variant="ghost">{s.discardDraft}</Button>
    </>
  )
  const band = editor.sourceUnavailable
    ? { actions: draftActions, text: s.sourceUnavailableHint, title: s.sourceUnavailable }
    : editor.permissionDowngraded
      ? { actions: draftActions, text: s.permissionDowngradedHint, title: s.permissionDowngraded }
      : editor.remoteConflict
        ? { actions: draftActions, text: s.remoteConflictHint, title: s.remoteConflict }
        : editor.newerVersionWaits
          ? {
            actions: (
              <Button onClick={loadNewer} size="sm" type="button" variant="outline">{s.loadNewerVersion}</Button>
            ),
            text: s.newerVersionByOtherHint,
            title: s.newerVersionByOther,
          }
          : null

  return (
    <>
      <SheetHead backLabel={t.common.back} closeLabel={t.common.close} onClose={onClose}>
        <SheetTitle id={titleId} ref={titleRef} tabIndex={-1}>{title}</SheetTitle>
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
            <DropdownMenuItem
              disabled={!stored || !editor.transferEnabled}
              onSelect={() => void editor.exportSelected()}
            >
              <Download aria-hidden className="text-muted-foreground" />
              {s.exportSkill}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem disabled={!editor.canDelete} onSelect={onDelete}>
              <Trash2 aria-hidden className="text-muted-foreground" />
              {t.common.delete}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SheetHead>

      <SheetBody className="flex flex-col">
        {band ? (
          <SheetBand actions={band.actions} title={band.title}>
            {band.text}
          </SheetBand>
        ) : null}
        <SkillLastEditorNotice
          actions={draft.dirty ? null : (
            <SkillAdoptButton
              dirty={draft.dirty}
              disabled={!editor.canSave}
              onAdopt={() => void adopt()}
              ref={adoptRef}
              skill={selected}
            />
          )}
          skill={selected}
          waiting={editor.newerVersionWaits || editor.remoteConflict}
        />
        {selected?.access.mode === 'shared' ? (
          <p className="flex items-center gap-1.5 pb-2 t-meta text-muted-foreground" data-template-shared>
            <Users aria-hidden className="icon-xs shrink-0" />
            {p.shared}
          </p>
        ) : null}
        {draft.error ? <p className="pb-2 t-meta text-warning" data-template-error role="alert">{draft.error}</p> : null}
        {draft.notice ? (
          <p className="pb-2 t-meta text-muted-foreground" data-skill-import-notice role="status">{draft.notice}</p>
        ) : null}

        <Fold open title={p.foldPurpose}>
          <SheetField htmlFor={`${ids}-title`} label={s.fieldTitle}>
            <Input
              disabled={!editable}
              id={`${ids}-title`}
              onChange={(event) => editor.patch({ title: event.target.value })}
              value={payload.title}
            />
          </SheetField>
          <SheetField htmlFor={`${ids}-label`} label={p.labelLabel}>
            <div className="inqtrix-prefixed-field">
              <span aria-hidden className="t-mono text-muted-foreground">/</span>
              <input
                autoComplete="off"
                className="t-mono min-w-0 flex-1 border-0 bg-transparent text-foreground outline-none placeholder:text-muted-foreground disabled:opacity-50"
                disabled={!editable}
                id={`${ids}-label`}
                onChange={(event) => editor.patch({
                  label: event.target.value.toLowerCase().replace(/[^a-z0-9-]/g, '-'),
                })}
                placeholder={skillCallName('sprechzettel').slice(1)}
                value={payload.label}
              />
            </div>
          </SheetField>
          <SheetField hint={s.fieldDescriptionHint} htmlFor={`${ids}-description`} label={s.fieldDescription}>
            <Input
              disabled={!editable}
              id={`${ids}-description`}
              onChange={(event) => editor.patch({ description: event.target.value })}
              value={payload.description}
            />
          </SheetField>
          <SheetField hint={s.fieldWhenToUseHint} htmlFor={`${ids}-when`} label={s.fieldWhenToUse}>
            <Input
              disabled={!editable}
              id={`${ids}-when`}
              onChange={(event) => editor.patch({ when_to_use: event.target.value })}
              value={payload.when_to_use}
            />
          </SheetField>
        </Fold>

        <Fold open title={p.foldInstructions}>
          <SheetField hint={s.fieldInstructionsHint} htmlFor={`${ids}-instructions`} label={s.fieldInstructions}>
            <div className="relative min-w-0">
              <Textarea
                kind="prompt"
                disabled={!editable}
                id={`${ids}-instructions`}
                onChange={(event) => editor.patch({ instructions_markdown: event.target.value })}
                value={payload.instructions_markdown}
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
            <div className="flex items-center justify-end gap-1 t-meta text-muted-foreground">
              {t.textImprove.improve}
              <TextImproveButton
                disabled={!editable || !payload.instructions_markdown.trim() || !textImproveEnabled}
                isLoading={editor.improvement.isImproving}
                label={t.textImprove.improve}
                loadingLabel={t.textImprove.improving}
                onClick={() => void editor.improve()}
                reduceMotion={reduceMotion}
              />
            </div>
          </SheetField>
        </Fold>

        <Fold
          title={p.foldQuestions}
          trailing={<span className="t-meta tabular-nums text-muted-foreground">{points.length}/{MAX_SKILL_POINTS}</span>}
        >
          <p className="t-meta text-muted-foreground">{s.pointsHint}</p>
          {editor.uncovered.length > 0 ? (
            <p className="t-meta text-warning" role="status">
              {fill(s.pointsUncovered, { names: editor.uncovered.join(', ') })}
            </p>
          ) : null}
          {points.map((point, index) => {
            const bound = Boolean(point.name) && editor.placeholderNames.includes(point.name)
            return (
              <div className="flex flex-col gap-2" data-skill-point key={`${point.name || 'free'}-${index}`}>
                <div className="flex items-center justify-between gap-2">
                  <span className="t-label text-foreground">
                    {point.name ? `{{${point.name}}}${bound ? '' : ` · ${s.pointOrphaned}`}` : s.pointFree}
                  </span>
                  <span className="flex items-center gap-2">
                    <label className="flex items-center gap-1.5 t-meta text-muted-foreground">
                      <input
                        checked={point.required}
                        disabled={!editable}
                        onChange={(event) => editor.patchPoint(index, { required: event.target.checked })}
                        type="checkbox"
                      />
                      {s.pointRequired}
                    </label>
                    {bound ? null : (
                      <Button
                        aria-label={s.pointRemove}
                        disabled={!editable}
                        onClick={() => editor.patch({ clarification_points: points.filter((_item, at) => at !== index) })}
                        size="icon"
                        type="button"
                        variant="ghost"
                      >
                        <X />
                      </Button>
                    )}
                  </span>
                </div>
                <Input
                  aria-label={s.pointQuestionPlaceholder}
                  disabled={!editable}
                  onChange={(event) => editor.patchPoint(index, { question: event.target.value })}
                  placeholder={s.pointQuestionPlaceholder}
                  value={point.question}
                />
                <Input
                  aria-label={s.pointOptionsPlaceholder}
                  disabled={!editable}
                  onChange={(event) => editor.patchPoint(index, {
                    options: event.target.value
                      .split(',')
                      .map((label) => label.trim())
                      .filter(Boolean)
                      .slice(0, MAX_POINT_OPTIONS)
                      .map((label) => ({ label })),
                  })}
                  placeholder={s.pointOptionsPlaceholder}
                  value={point.options.map((option) => option.label).join(', ')}
                />
                <Input
                  aria-label={s.pointAssumptionPlaceholder}
                  disabled={!editable}
                  onChange={(event) => editor.patchPoint(index, { default_assumption: event.target.value })}
                  placeholder={s.pointAssumptionPlaceholder}
                  value={point.default_assumption}
                />
              </div>
            )
          })}
          <Button
            className="self-start"
            disabled={!editable || points.length >= MAX_SKILL_POINTS}
            onClick={() => editor.patch({ clarification_points: [...points, emptySkillPoint()] })}
            size="sm"
            type="button"
            variant="outline"
          >
            <Plus />
            {s.pointAdd}
          </Button>
        </Fold>

        <Fold title={p.foldResult}>
          <ChoiceField
            choices={[
              { label: s.deliverableAuto, value: '' },
              { label: p.deliverableAnswer, value: 'chat' },
              { label: 'Canvas', value: 'canvas' },
              { label: 'E-Mail', value: 'email' },
              { label: s.deliverableTalkingPoints, value: 'talking_points' },
            ]}
            disabled={!editable}
            id={`${ids}-deliverable`}
            label={s.fieldDeliverable}
            onChange={(deliverable) => editor.patch({ deliverable: deliverable as SkillPayload['deliverable'] })}
            value={payload.deliverable}
          />
          <SkillPlanField
            editable={editable}
            id={`${ids}-plan`}
            onChange={(requires_plan) => editor.patch({ requires_plan })}
            skill={selected}
            value={payload.requires_plan}
          />
          <SkillToolsField
            editable={editable}
            onChange={(allowed_tools) => editor.patch({ allowed_tools })}
            skill={selected}
            value={payload.allowed_tools}
          />
        </Fold>

        <Fold title={p.foldCalling}>
          <SkillInvocationField
            editable={editable}
            id={`${ids}-invocation`}
            onChange={(invocation) => editor.patch({ invocation })}
            skill={selected}
            value={payload.invocation}
          />
          <ChoiceField
            choices={[
              { label: s.pinNone, value: '' },
              { label: 'high', value: 'high' },
              { label: 'mid', value: 'mid' },
              { label: 'fast', value: 'fast' },
            ]}
            disabled={!editable}
            hint={s.fieldPinsHint}
            id={`${ids}-tier`}
            label={s.fieldModelTier}
            onChange={(tier) => editor.patch({ model_tier: tier as SkillPayload['model_tier'] })}
            value={payload.model_tier}
          />
          <ChoiceField
            choices={[
              { label: s.pinNone, value: '' },
              ...['minimal', 'low', 'medium', 'high', 'xhigh'].map((effort) => ({ label: effort, value: effort })),
            ]}
            disabled={!editable}
            id={`${ids}-effort`}
            label={s.fieldEffort}
            onChange={(effort) => editor.patch({ effort })}
            value={payload.effort}
          />
          <SheetField htmlFor={`${ids}-argument`} label={s.fieldArgumentHint}>
            <Input
              disabled={!editable}
              id={`${ids}-argument`}
              onChange={(event) => editor.patch({ argument_hint: event.target.value })}
              value={payload.argument_hint}
            />
          </SheetField>
          <SwitchRow
            checked={payload.include_in_autocomplete}
            description={s.fieldAutocompleteHint}
            disabled={!editable}
            onChange={(include_in_autocomplete) => editor.patch({ include_in_autocomplete })}
            title={s.fieldAutocomplete}
          />
        </Fold>
      </SheetBody>

      <SheetFoot>
        <State size="meta" tone={draft.dirty ? 'attention' : stored ? 'done' : undefined}>
          {draft.dirty ? p.unsaved : stored ? p.saved : p.notSavedYet}
        </State>
        <Button
          className="ml-auto"
          data-template-save
          aria-disabled={idle || undefined}
          disabled={!editor.canSave}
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
