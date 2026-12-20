import { useEffect, useId, useMemo, useRef, useState, type Dispatch } from 'react'
import { useReducedMotion } from 'motion/react'

import { Library, Paperclip, Plus, Search, Upload, Users } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Card, CardFoot, CardHead, CardText, Gallery } from '@/components/ui/card'
import { Dialog } from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { EmptyState } from '@/components/ui/empty-state'
import { PageHead, PageHeadActions, PageSearch, PageTitle } from '@/components/ui/page-head'
import { Segmented } from '@/components/ui/segmented'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Sheet, SheetBeside, SheetLayout } from '@/components/ui/sheet'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { projectChatRules } from '@/features/project/selectors'
import type { ChatRuleRecord, ProjectState } from '@/features/project/types'
import type { ResearchDeskAction } from '@/features/researchDesk/state'
import { PLACE_BY_VIEW } from '@/features/researchDesk/frame/places'
import type { SkillInfo } from '@/features/skills/skillLibrary'
import type { SkillsApiHandle } from '@/features/skills/useSkillsApi'
import type { TextImprovementApiOptions } from '@/features/textImprove'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { RuleSheet } from './RuleSheet'
import { SkillLastEditorBadge, SkillSheet } from './SkillSheet'
import {
  TEMPLATE_KINDS,
  agentDeskBlock,
  agentDeskBlockText,
  changedLabel,
  emptyGallery,
  matchingTemplates,
  templateCounts,
  templateItems,
  templateKind,
  type TemplateItem,
  type TemplateKind,
} from './templates'
import { useRuleEditor, type RuleDraft } from './useRuleEditor'
import { useSkillEditor, type SkillDraft } from './useSkillEditor'
import type { TemplateSyncHandle } from './useTemplateSync'
import { takePlaceRequest, usePlaceRequest } from '@/features/researchDesk/placeRequest'
import { fill } from '@/i18n/fill'

/** A sheet for a rule, and the wider one a skill's parts need, in rem. */
const SHEET_WIDTH = { rule: 30, skill: 35 } as const

/** What is open in the sheet: a rule or a skill, and the how-manieth opening
 * it is, which stays the same while the thing is edited and saved. */
type Opened = { nth: number; type: 'rule' | 'skill' }

/**
 * An unsaved draft outlives the page: whoever leaves the templates with one
 * finds it open again on return. It belongs to the project it was written
 * in and is dropped when another one is open by then.
 */
let keptDraft: { of: string; opened: Opened; rule: RuleDraft; skill: SkillDraft } | null = null
const NO_SKILLS: SkillInfo[] = []

type PromptLibraryWorkspaceProps = {
  /** The server's ceiling for a rule attached in the Agent Desk; null when it names none. */
  agentRuleCharLimit?: number | null
  dispatch: Dispatch<ResearchDeskAction>
  /** The demo keeps its rules in the browser: the Agent Desk takes them by their local ids. */
  isDemoMode?: boolean
  onRequestedResourceHandled?: () => void
  requestedResource?: {
    resourceId: string
    resourceType: 'prompt_template' | 'skill_template'
  } | null
  sharing?: {
    onShareRule: (rule: ChatRuleRecord) => void
    onShareSkill: (skill: SkillInfo) => void
  } | null
  /** The skills of this workspace; null where the server offers none. */
  skillsApi?: SkillsApiHandle | null
  state: ProjectState
  templateSync?: TemplateSyncHandle | null
  textImprovement: Omit<TextImprovementApiOptions, 'locale'>
}

/**
 * The templates: instructions, functions, context packs and skills in one
 * gallery. A card says how its template is called and where it counts; a
 * click opens it in the sheet beside the gallery, where it is written,
 * improved, shared and deleted. Closing the sheet or opening another card
 * over unsaved changes asks first.
 */
export function PromptLibraryWorkspace({
  agentRuleCharLimit = null,
  dispatch,
  isDemoMode = false,
  onRequestedResourceHandled,
  requestedResource = null,
  sharing = null,
  skillsApi = null,
  state,
  templateSync = null,
  textImprovement,
}: PromptLibraryWorkspaceProps) {
  const { locale, t } = useLocale()
  const p = t.promptLibrary
  const reduceMotion = Boolean(useReducedMotion())
  const titleId = useId()
  const project = `${textImprovement.workspaceId}:${state.projectEpoch}`
  const [kept] = useState(() => (keptDraft?.of === project ? keptDraft : null))

  const rules = useMemo(() => projectChatRules(state), [state.chatRuleOrder, state.chatRules])
  const skills = skillsApi?.skills ?? NO_SKILLS
  const terms = useMemo(
    () => ({ ceiling: agentRuleCharLimit, localIds: isDemoMode }),
    [agentRuleCharLimit, isDemoMode],
  )
  const items = useMemo(() => templateItems(rules, skills, terms), [rules, skills, terms])
  const [kind, setKind] = useState<TemplateKind | 'all'>('all')
  const [query, setQuery] = useState('')
  const found = matchingTemplates(items, 'all', query, t)
  const counts = templateCounts(found)
  const shown = matchingTemplates(found, kind, '', t)
  const empty = emptyGallery({ all: items.length, kind, query, shown: shown.length })
  const kinds = TEMPLATE_KINDS.filter((entry) => entry.id !== 'skill' || skillsApi !== null)
  const kindChoices = [
    { count: counts.all, label: p.allFilter, value: 'all' as const },
    ...kinds.map((entry) => ({ count: counts[entry.id], label: entry.plural(t), value: entry.id })),
  ]

  const [opened, setOpened] = useState<Opened | null>(kept?.opened ?? null)
  const openings = useRef(kept?.opened.nth ?? 0)
  /** What waits for an answer about unsaved changes. */
  const [waiting, setWaiting] = useState<(() => void) | null>(null)
  /** The question before deleting is open. */
  const [deleting, setDeleting] = useState(false)
  const [preview, setPreview] = useState<string | null>(null)
  const importRef = useRef<HTMLInputElement>(null)
  const close = () => setOpened(null)
  const ruleEditor = useRuleEditor({
    dispatch,
    initialDraft: kept?.rule,
    locale,
    onGone: close,
    rules,
    state,
    t,
    templateSync,
    textImprovement,
  })
  const skillEditor = useSkillEditor({
    api: skillsApi,
    initialDraft: kept?.skill,
    locale,
    onGone: close,
    t,
    textImprovement,
  })
  const dirty = opened?.type === 'rule'
    ? ruleEditor.draft.isDirty
    : opened?.type === 'skill' ? skillEditor.draft.dirty : false
  const openKey = opened?.type === 'rule'
    ? `rule:${ruleEditor.draft.selectedRuleId}`
    : opened?.type === 'skill' ? `skill:${skillEditor.draft.selectedId}` : null

  // The draft a person leaves the page with waits for the return.
  const leaving = useRef({ dirty, opened, rule: ruleEditor.draft, skill: skillEditor.draft })
  leaving.current = { dirty, opened, rule: ruleEditor.draft, skill: skillEditor.draft }
  useEffect(() => () => {
    const last = leaving.current
    keptDraft = last.opened && last.dirty
      ? { of: project, opened: last.opened, rule: last.rule, skill: last.skill }
      : null
  }, [project])
  // The browser asks before it drops an unsaved draft with the page.
  useEffect(() => {
    if (!dirty) return undefined
    const ask = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', ask)
    return () => window.removeEventListener('beforeunload', ask)
  }, [dirty])

  /** Runs at once, or once the person has said what happens to unsaved changes. */
  const afterUnsaved = (run: () => void) => {
    if (dirty) setWaiting(() => run)
    else run()
  }
  const show = (type: Opened['type']) => {
    openings.current += 1
    setOpened({ nth: openings.current, type })
  }
  const openItem = (item: TemplateItem) => {
    if (item.key === openKey) return
    afterUnsaved(() => {
      if (item.rule) ruleEditor.load(item.rule)
      else skillEditor.load(item.skill)
      show(item.rule ? 'rule' : 'skill')
    })
  }
  const openNew = (kindId: TemplateKind) => afterUnsaved(() => {
    if (kindId === 'skill') skillEditor.load(null)
    else ruleEditor.load(null, kindId)
    show(kindId === 'skill' ? 'skill' : 'rule')
  })
  const requestClose = () => afterUnsaved(close)
  const duplicate = () => {
    if (opened?.type === 'rule') ruleEditor.keepAsCopy()
    else skillEditor.keepAsCopy()
    show(opened?.type ?? 'rule')
  }
  const saveOpen = () => (opened?.type === 'skill' ? skillEditor.save() : ruleEditor.save())
  const removeOpen = async () => {
    setDeleting(false)
    const gone = opened?.type === 'skill' ? await skillEditor.remove() : await ruleEditor.remove()
    if (gone) close()
  }
  const importSkill = (file: File) => afterUnsaved(() => {
    void skillEditor.importFile(file).then((imported) => {
      if (imported) show('skill')
    })
  })

  // A template someone shared opens when the page is asked for it.
  useEffect(() => {
    if (!requestedResource) return
    const item = items.find((candidate) => (
      requestedResource.resourceType === 'skill_template'
        ? candidate.skill?.id === requestedResource.resourceId
        : candidate.rule?.serverTemplateId === requestedResource.resourceId
          || candidate.rule?.id === requestedResource.resourceId
    ))
    if (!item) return
    openItem(item)
    onRequestedResourceHandled?.()
  }, [requestedResource, items])

  const openTitle = opened?.type === 'skill'
    ? skillEditor.selected?.title || skillEditor.draft.payload.title || p.kindSkill
    : ruleEditor.selectedRule?.title ?? (ruleEditor.draft.title || templateKind(ruleEditor.draft.category).label(t))
  const stop = shown.find((item) => item.key === openKey) ?? shown[0]
  const now = Date.now()
  const syncError = templateSync?.error || skillsApi?.error || null

  // What another part of the app asked this page to show, such as the
  // search: a template in its sheet, or the sheet of a new one. Unsaved
  // changes are asked about first, as for a card.
  const request = usePlaceRequest('prompt-library')
  useEffect(() => {
    if (!request) return
    if (request.kind === 'template') {
      const item = items.find((entry) => entry.key === request.key)
      // A template that has not arrived yet keeps the request waiting.
      if (!item || !takePlaceRequest('prompt-library', request)) return
      openItem(item)
    } else if (request.kind === 'new-template') {
      if (takePlaceRequest('prompt-library', request)) openNew(request.type)
    }
  }, [items, request])

  return (
    <SheetLayout
      className="h-[calc(100svh-var(--frame-top))] bg-background"
      data-templates
      onKeyDown={(event) => {
        // Save with the keyboard while a template is open. The browser's own
        // "save page" never opens here; what is saved is not saved again.
        if (!opened || event.key.toLowerCase() !== 's' || !(event.metaKey || event.ctrlKey)) return
        event.preventDefault()
        const fresh = opened.type === 'rule' && ruleEditor.selectedRule === null
        if (dirty || fresh) void saveOpen()
      }}
    >
      <SheetBeside className="flex flex-col">
        <PageHead>
          <PageTitle>{p.title}</PageTitle>
          <PageHeadActions>
            <PageSearch
              clearLabel={t.common.clearSearch}
              label={p.searchPlaceholder}
              onChange={setQuery}
              placeholder={p.searchPlaceholder}
              value={query}
            />
            <input
              accept=".md,text/markdown"
              className="hidden"
              onChange={(event) => {
                const file = event.target.files?.[0]
                event.target.value = ''
                if (file) importSkill(file)
              }}
              ref={importRef}
              type="file"
            />
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button data-template-new type="button">
                  <Plus />
                  <span className="narrow-place:sr-only">{p.newTemplate}</span>
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                {kinds.map((entry) => {
                  const Icon = entry.icon
                  return (
                    <DropdownMenuItem data-template-kind={entry.id} key={entry.id} onSelect={() => openNew(entry.id)}>
                      <Icon aria-hidden className="text-muted-foreground" />
                      <span className="flex min-w-0 flex-col">
                        <span>{entry.label(t)}</span>
                        <span className="t-meta text-muted-foreground">{entry.hint(t)}</span>
                      </span>
                    </DropdownMenuItem>
                  )
                })}
                {skillsApi ? (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem
                      disabled={!skillsApi.transferEnabled}
                      onSelect={() => importRef.current?.click()}
                    >
                      <Upload aria-hidden className="text-muted-foreground" />
                      <span className="flex min-w-0 flex-col">
                        <span>{p.importSkill}</span>
                        {skillsApi.transferEnabled ? null : (
                          <span className="t-meta text-muted-foreground">{t.skills.transferDemoHint}</span>
                        )}
                      </span>
                    </DropdownMenuItem>
                  </>
                ) : null}
              </DropdownMenuContent>
            </DropdownMenu>
          </PageHeadActions>
        </PageHead>

        {syncError ? (
          <p className="inqtrix-page-column mb-2 t-meta text-warning" data-templates-sync-error role="alert">
            {p.syncFailed}: {syncError}
          </p>
        ) : null}

        {/* Five fields with their words do not fit a narrow place: there the
            same choice is a list that opens. */}
        <div className="inqtrix-page-column flex pb-3 narrow-place:hidden" data-templates-kinds="switch">
          <Segmented label={p.kindFilter} onChange={setKind} options={kindChoices} value={kind} />
        </div>
        <div className="inqtrix-page-column pb-3 roomy-place:hidden" data-templates-kinds="list">
          <Select onValueChange={(next) => setKind(next as TemplateKind | 'all')} value={kind}>
            <SelectTrigger aria-label={p.kindFilter}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {kindChoices.map((choice) => (
                <SelectItem key={choice.value} value={choice.value}>{choice.label} · {choice.count}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>

        <div className="inqtrix-page-column min-h-0 flex-1 overflow-y-auto pb-4" data-templates-scroll>
          {shown.length > 0 ? (
            <Gallery data-templates-gallery>
              {shown.map((item) => (
                <TemplateCard
                  item={item}
                  key={item.key}
                  now={now}
                  onOpen={() => openItem(item)}
                  selected={item.key === openKey}
                  tabStop={item === stop}
                />
              ))}
            </Gallery>
          ) : empty === 'empty' ? (
            <EmptyState
              action={(
                <Button onClick={() => openNew('instruction')} type="button">
                  <Plus />
                  {p.newTemplate}
                </Button>
              )}
              body={p.emptyBody}
              data-templates-empty
              icon={Library}
              title={p.emptyTitle}
            />
          ) : empty === 'kind' && kind !== 'all' ? (
            <EmptyState
              action={(
                <Button onClick={() => openNew(kind)} type="button">
                  <Plus />
                  {p.newTemplate}
                </Button>
              )}
              body={templateKind(kind).hint(t)}
              data-templates-kind-empty={kind}
              icon={templateKind(kind).icon}
              title={templateKind(kind).none(t)}
            />
          ) : (
            <EmptyState
              action={(
                <Button
                  onClick={() => {
                    setQuery('')
                    setKind('all')
                  }}
                  type="button"
                  variant="outline"
                >
                  {p.clearFilter}
                </Button>
              )}
              body={p.nothingFoundBody}
              data-templates-none
              icon={Search}
              title={p.nothingFound}
            />
          )}
        </div>
      </SheetBeside>

      <Sheet
        labelledBy={titleId}
        name={opened?.type === 'skill' ? 'skill' : 'template'}
        onClose={requestClose}
        open={opened !== null}
        resizeLabel={t.common.resizeSheet}
        subject={opened ? String(opened.nth) : undefined}
        width={SHEET_WIDTH[opened?.type ?? 'rule']}
      >
        {opened?.type === 'skill' ? (
          <SkillSheet
            // A sheet starts afresh with every opening: what the last one showed
            // of its own (a name being changed, a tick) does not carry over.
            key={opened.nth}
            editor={skillEditor}
            onClose={requestClose}
            onDelete={() => setDeleting(true)}
            onDuplicate={duplicate}
            onShare={sharing && skillEditor.selected?.access.mode === 'owner'
              ? () => sharing.onShareSkill(skillEditor.selected!)
              : undefined}
            reduceMotion={reduceMotion}
            textImproveEnabled={Boolean(textImprovement.enabled)}
            titleId={titleId}
          />
        ) : (
          <RuleSheet
            key={opened?.nth}
            agentDeskBlock={ruleEditor.selectedRule && !ruleEditor.draft.isDirty
              ? agentDeskBlockText(agentDeskBlock(ruleEditor.selectedRule, terms), locale, t)
              : null}
            editor={ruleEditor}
            onClose={requestClose}
            onDelete={() => setDeleting(true)}
            onDuplicate={duplicate}
            onPreview={() => setPreview(ruleEditor.preview())}
            onShare={sharing
              && ruleEditor.selectedRule?.serverTemplateId
              && ruleEditor.selectedRule.access?.mode !== 'shared'
              ? () => sharing.onShareRule(ruleEditor.selectedRule!)
              : undefined}
            reduceMotion={reduceMotion}
            textImproveEnabled={Boolean(textImprovement.enabled)}
            titleId={titleId}
          />
        )}
      </Sheet>

      <Dialog
        closeLabel={t.common.close}
        footer={(
          <>
            <Button onClick={() => setWaiting(null)} type="button" variant="ghost">{p.keepEditing}</Button>
            <Button
              data-template-discard
              onClick={() => {
                const run = waiting
                setWaiting(null)
                run?.()
              }}
              type="button"
              variant="outline"
            >
              {p.discard}
            </Button>
            <Button
              disabled={opened?.type === 'skill' ? !skillEditor.canSave : !ruleEditor.canSave}
              onClick={() => {
                const run = waiting
                setWaiting(null)
                void saveOpen().then((saved) => {
                  if (saved) run?.()
                })
              }}
              type="button"
            >
              {t.common.save}
            </Button>
          </>
        )}
        onClose={() => setWaiting(null)}
        open={waiting !== null}
        title={p.discardTitle}
      >
        <p className="t-body text-foreground">{p.discardBody}</p>
      </Dialog>

      <Dialog
        closeLabel={t.common.close}
        footer={(
          <>
            <Button onClick={() => setDeleting(false)} type="button" variant="ghost">{t.common.cancel}</Button>
            <Button data-template-delete onClick={() => void removeOpen()} type="button" variant="destructive">
              {t.common.delete}
            </Button>
          </>
        )}
        onClose={() => setDeleting(false)}
        open={deleting}
        title={p.deleteTitle}
      >
        <p className="t-body text-foreground">{fill(p.deleteBody, { title: openTitle })}</p>
      </Dialog>

      <Dialog
        closeLabel={t.common.close}
        description={p.previewHint}
        onClose={() => setPreview(null)}
        open={preview !== null}
        title={p.previewLabel}
      >
        <pre className="inqtrix-template-preview t-mono" data-template-preview>{preview}</pre>
      </Dialog>
    </SheetLayout>
  )
}

/** One template in the gallery: what it is, how it is called, where it counts. */
function TemplateCard({
  item,
  now,
  onOpen,
  selected,
  tabStop,
}: {
  item: TemplateItem
  now: number
  onOpen: () => void
  selected: boolean
  /** The card Tab stops at; the arrow keys reach the others. */
  tabStop: boolean
}) {
  const { locale, t } = useLocale()
  const p = t.promptLibrary
  const kind = templateKind(item.kind)
  const AgentDesk = PLACE_BY_VIEW.agent.icon
  const Editor = PLACE_BY_VIEW.editor.icon
  const blocked = agentDeskBlockText(item.agentDeskBlock, locale, t)
  return (
    <Card data-template={item.key} onClick={onOpen} selected={selected} tabIndex={tabStop ? 0 : -1}>
      <CardHead
        detail={item.callName}
        icon={kind.icon}
        title={item.title}
        trailing={item.shared ? (
          <span className="flex shrink-0 items-center gap-1 t-meta text-muted-foreground" data-template-shared>
            <Users aria-hidden className="icon-xs" />
            {p.shared}
          </span>
        ) : null}
      />
      <CardText>{item.text}</CardText>
      {!item.shared && item.skill && <SkillLastEditorBadge skill={item.skill} />}
      <CardFoot className="mt-auto">
        <span className="inqtrix-kind-tag t-caption" data-template-kind-tag>{kind.label(t)}</span>
        {item.agentDesk ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <span
                aria-label={blocked ? `${p.notInAgentDesk}: ${blocked}` : p.inAgentDesk}
                className="inqtrix-place-mark"
                data-blocked={blocked ? '' : undefined}
                data-template-place="agent"
                role="img"
              >
                <AgentDesk aria-hidden className="icon-xs" />
              </span>
            </TooltipTrigger>
            <TooltipContent>{blocked ? `${p.notInAgentDesk}: ${blocked}` : p.inAgentDesk}</TooltipContent>
          </Tooltip>
        ) : null}
        {item.editor ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <span aria-label={p.inEditor} className="inqtrix-place-mark" data-template-place="editor" role="img">
                <Editor aria-hidden className="icon-xs" />
              </span>
            </TooltipTrigger>
            <TooltipContent>{p.inEditor}</TooltipContent>
          </Tooltip>
        ) : null}
        {item.files > 0 ? (
          <span className="flex items-center gap-1" data-template-files-count>
            <Paperclip aria-hidden className="icon-xs" />
            <span className="sr-only">{countLabel(item.files, p.filesOne, p.files, String(item.files))}</span>
            <span aria-hidden>{item.files}</span>
          </span>
        ) : null}
        <span className="ml-auto shrink-0">{changedLabel(item.updatedAt, now, locale, t)}</span>
      </CardFoot>
    </Card>
  )
}
