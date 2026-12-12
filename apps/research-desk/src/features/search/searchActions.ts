import {
  Binoculars,
  FileText,
  Languages,
  Layers,
  MessageSquarePlus,
  PanelLeftOpen,
  Settings,
  Shield,
  SunMoon,
  Upload,
  type LucideIcon,
} from '@/components/icons'
import { LOCALES, type Locale } from '@/i18n/locales'
import type { TranslationDictionary } from '@/i18n/translations'
import { TEMPLATE_KINDS, type TemplateKind } from '@/features/promptLibrary/templates'
import { PLACES, type PlaceView } from '@/features/researchDesk/frame/places'
import { THEME_MODES, type ThemeMode } from '@/theme/themes'

import type { SearchItem } from './searchModel'
import { fill } from '@/i18n/fill'

/** One action of the search: its name, the words it is found by, what it
 * does, and the key that does the same. */
export type SearchAction = {
  icon: LucideIcon
  id: string
  /** The key that does the same, as a key hint names it. */
  keys?: string
  /** Words it is found by that it does not show. */
  keywords: readonly string[]
  run: () => void
  /** Offered before anything is typed. */
  suggested?: boolean
  title: string
}

/** What the actions do: each the handle the app has for it already. An
 * action whose handle is missing is not offered. */
export type ActionHandles = {
  /** Opens the administration; missing for whoever does not administer. */
  admin?: () => void
  appearance: { now: ThemeMode; set: (mode: ThemeMode) => void }
  /** Opens the sheet that creates an index; missing where the knowledge takes nothing. */
  createIndex?: () => void
  language: { now: Locale; set: (locale: Locale) => void }
  newDocument: () => void
  newResearch: () => void
  newSession: () => void
  /** Opens the sheet of a new template of a kind; skills only where there are any. */
  newTemplate: { kinds: readonly TemplateKind[]; open: (kind: TemplateKind) => void }
  openPlace: (place: PlaceView) => void
  settings: { keys: string; open: () => void }
  toggleSidebar: () => void
  upload: () => void
}

const words = (list: string) => list.split(',').map((word) => word.trim()).filter(Boolean)

/** The actions in the order the search lists them among equal matches. */
export function searchActions(handles: ActionHandles, t: TranslationDictionary): SearchAction[] {
  const a = t.search.action
  const k = t.search.keywords
  const place = (label: string) => fill(a.openPlace, { place: label })
  const appearance: SearchAction[] = THEME_MODES
    .filter((mode) => mode !== handles.appearance.now)
    .map((mode) => ({
      icon: SunMoon,
      id: `appearance-${mode}`,
      keywords: words(k.appearance),
      run: () => handles.appearance.set(mode),
      title: `${t.common.theme}: ${t.common[mode]}`,
    }))
  const language: SearchAction[] = LOCALES
    .filter((locale) => locale !== handles.language.now)
    .map((locale) => ({
      icon: Languages,
      id: `language-${locale}`,
      keywords: words(k.language),
      run: () => handles.language.set(locale),
      title: `${t.common.language}: ${locale === 'de' ? a.german : a.english}`,
    }))
  const templates: SearchAction[] = handles.newTemplate.kinds.flatMap((kind) => {
    const entry = TEMPLATE_KINDS.find((candidate) => candidate.id === kind)
    return entry ? [{
      icon: entry.icon,
      id: `template-${kind}`,
      keywords: words(k.template),
      run: () => handles.newTemplate.open(kind),
      title: a.newTemplate[kind],
    }] : []
  })
  return [
    { icon: MessageSquarePlus, id: 'new-session', keywords: words(k.newSession), run: handles.newSession, suggested: true, title: a.newSession },
    { icon: Binoculars, id: 'new-research', keywords: words(k.newResearch), run: handles.newResearch, suggested: true, title: a.newResearch },
    { icon: FileText, id: 'new-document', keywords: words(k.newDocument), run: handles.newDocument, suggested: true, title: a.newDocument },
    { icon: Upload, id: 'upload', keywords: words(k.upload), run: handles.upload, suggested: true, title: a.upload },
    ...(handles.createIndex
      ? [{ icon: Layers, id: 'create-index', keywords: words(k.createIndex), run: handles.createIndex, title: a.createIndex }]
      : []),
    ...templates,
    { icon: Settings, id: 'settings', keys: handles.settings.keys, keywords: words(k.settings), run: handles.settings.open, suggested: true, title: a.settings },
    ...(handles.admin ? [{ icon: Shield, id: 'admin', keywords: words(k.admin), run: handles.admin, title: a.admin }] : []),
    ...appearance,
    ...language,
    { icon: PanelLeftOpen, id: 'sidebar', keywords: words(k.sidebar), run: handles.toggleSidebar, title: a.sidebar },
    ...PLACES.map((entry) => ({
      icon: entry.icon,
      id: entry.searchId,
      keywords: [],
      run: () => handles.openPlace(entry.view),
      title: place(entry.label(t)),
    })),
  ]
}

/** The actions as rows of the search; among equal matches they keep their order. */
export function actionItems(actions: readonly SearchAction[]): SearchItem[] {
  return actions.map((action, index) => ({
    focus: 'own' as const,
    icon: action.icon,
    id: action.id,
    keys: action.keys,
    keywords: action.keywords,
    recency: actions.length - index,
    run: action.run,
    title: action.title,
  }))
}
