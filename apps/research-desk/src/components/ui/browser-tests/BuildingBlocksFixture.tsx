import { useState, type CSSProperties, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/inter/index.css'

import { Bot, Download, FileText, FolderInput, ListOrdered, MoreHorizontal, Plus, Search, Trash2, Zap } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Card, CardFoot, CardHead, CardText, Gallery } from '@/components/ui/card'
import {
  DataList,
  DataListBody,
  DataListCell,
  DataListCheck,
  DataListColumn,
  DataListHead,
  DataListName,
  DataListRow,
} from '@/components/ui/data-list'
import { Dialog } from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { ExplorerHistoryRow, ExplorerItemRow } from '@/components/ui/explorer-list'
import { IconTile } from '@/components/ui/icon-tile'
import { Input } from '@/components/ui/input'
import { PageHead, PageHeadActions, PageSearch, PageTitle } from '@/components/ui/page-head'
import { Segmented } from '@/components/ui/segmented'
import { SelectionBar, SelectionBarAction } from '@/components/ui/selection-bar'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import { TooltipProvider } from '@/components/ui/tooltip'
import { Window, WindowDismiss, WindowTitle } from '@/components/ui/window'
import { ThemeProvider } from '@/theme/ThemeProvider'
import '@/styles/globals.css'

// Standalone frontend test entry; never imported by the production application.
const params = new URLSearchParams(window.location.search)
for (const key of ['theme', 'themePreset', 'contrastMode']) {
  const value = params.get(key)
  if (value) localStorage.setItem(`inqtrix.researchDesk.${key}`, value)
  else localStorage.removeItem(`inqtrix.researchDesk.${key}`)
}

const TEXT_ROLES = [
  ['t-display', 'What would you like to work on?'],
  ['t-title', 'The title of a page'],
  ['t-section', 'The heading of a section'],
  ['t-card', 'The title of a card'],
  ['t-body', 'Reading text of the interface, a description or a hint.'],
  ['t-list', 'The name of a row'],
  ['t-list-regular', 'An entry of a list'],
  ['t-label', 'The label of a control'],
  ['t-meta', 'A subtitle or a helper text'],
  ['t-meta-sm', 'File metadata'],
  ['t-caption', 'The heading above a group'],
  ['t-hint', '12 results'],
] as const

const BUTTON_VARIANTS = ['default', 'outline', 'ghost', 'destructive', 'secondary', 'link'] as const
const BUTTON_SIZES = ['sm', 'default', 'lg'] as const
const GROUNDS = [
  ['page', 'bg-background'],
  ['sidebar', 'bg-canvas'],
  ['card', 'bg-card'],
] as const

function Block({ children, name, title }: { children: ReactNode; name: string; title: string }) {
  return (
    <section className="flex flex-col gap-3 border-b border-border py-5" data-block-group={name}>
      <h2 className="t-caption text-muted-foreground">{title}</h2>
      {children}
    </section>
  )
}

const TEMPLATES = [
  { call: '@rules:base', icon: Bot, kind: 'instruction', title: 'Base prompt' },
  { call: '@rules:briefing', icon: Bot, kind: 'instruction', title: 'Executive briefing' },
  { call: '@rules:editor', icon: Bot, kind: 'instruction', title: 'Copy editor' },
  { call: '@rules:summary', icon: ListOrdered, kind: 'instruction', title: 'Summarise' },
  { call: '/talking-points', icon: Zap, kind: 'skill', title: 'Talking points' },
  { call: '/mail-style', icon: Zap, kind: 'skill', title: 'Mail style' },
] as const

const KINDS = [
  { count: 6, label: 'All', value: 'all' },
  { count: 4, label: 'Instructions', value: 'instruction' },
  { count: 2, label: 'Skills', value: 'skill' },
] as const

/** A page of the library in small: its head, the switch between its kinds
 * and a gallery of cards, one of which is open. */
function LibraryBlock() {
  const [query, setQuery] = useState('')
  const [kind, setKind] = useState<(typeof KINDS)[number]['value']>('all')
  const [opened, setOpened] = useState<string | null>(null)
  const shown = TEMPLATES.filter((template) => (
    (kind === 'all' || template.kind === kind) && template.title.toLowerCase().includes(query.trim().toLowerCase())
  ))
  const stop = shown.find((template) => template.title === opened) ?? shown[0]
  return (
    <Block name="library" title="Page head, switch with counts, cards">
      <div className="inqtrix-place rounded-md border border-border" data-library>
        <PageHead>
          <PageTitle>Templates</PageTitle>
          <PageHeadActions>
            <PageSearch
              clearLabel="Clear the search"
              label="Search the templates"
              onChange={setQuery}
              placeholder="Search the templates"
              value={query}
            />
            <Button><Plus /><span className="narrow-place:sr-only">New template</span></Button>
          </PageHeadActions>
        </PageHead>
        <div className="inqtrix-page-column flex flex-col gap-3 pb-4">
          <Segmented className="self-start" label="Kind" onChange={setKind} options={KINDS} value={kind} />
          <Gallery data-gallery>
            {shown.map((template) => (
              <Card
                key={template.title}
                onClick={() => setOpened(template.title)}
                selected={opened === template.title}
                tabIndex={template === stop ? 0 : -1}
              >
                <CardHead detail={template.call} icon={template.icon} title={template.title} />
                <CardText>
                  Sum up for the management: first the decision, then three reasons, then risks and open points,
                  at most one page, every number with its source and every claim with the place it stands on.
                </CardText>
                <CardFoot><span>{template.kind}</span><span className="ml-auto">today</span></CardFoot>
              </Card>
            ))}
          </Gallery>
          <div className="flex items-center gap-3">
            <IconTile data-tile="md" icon={Bot} />
            <IconTile data-tile="lg" icon={Bot} size="lg" />
          </div>
        </div>
      </div>
    </Block>
  )
}

/** A window with what may open in one: a field, a menu and a dialog. */
const FILES = [
  { added: '12 Nov', call: '@files:ai-act', collection: 'Legal basis', knowledge: 'EU law', size: '2.4 MB', title: 'EU-AI-Act.pdf' },
  { added: '12 Nov', call: '@files:annex-iii', collection: 'Legal basis', knowledge: 'EU law', size: '389 KB', title: 'AI-Act-Annex-III.pdf' },
  { added: '8 Nov', call: '@files:vendors', collection: 'Vendors and market', knowledge: null, size: '209 KB', title: 'Vendor-comparison-2026.xlsx' },
  { added: '5 Nov', call: '@files:guideline', collection: 'Own documents', knowledge: null, size: '94 KB', title: 'AI-guideline-internal.md' },
  { added: '3 Nov', call: '@files:risks', collection: 'Own documents', knowledge: null, size: '335 KB', title: 'Risk-register-2026.xlsx' },
] as const

/** A list with a head row in small: files that can be opened and checked,
 * the bar for what is checked, and jobs running on three of the rows. */
function ListBlock() {
  const [checked, setChecked] = useState<ReadonlySet<string>>(() => new Set())
  const [opened, setOpened] = useState<string | null>(null)
  const [moved, setMoved] = useState(0)
  const toggle = (title: string) => setChecked((now) => {
    const next = new Set(now)
    if (next.has(title)) next.delete(title)
    else next.add(title)
    return next
  })
  const all = checked.size === FILES.length
  return (
    <Block name="list" title="List with a head row, bar for the selection">
      <div className="inqtrix-place inqtrix-selection-place rounded-md border border-border px-2 pb-16 pt-1" data-list-place>
        <DataList
          columns={{
            narrow: 'minmax(0, 1fr) auto',
            roomy: 'minmax(0, 1fr) 10rem 8rem',
            wide: 'minmax(0, 1fr) 10rem 5rem 5rem 8rem',
          }}
          label="Files"
          selectable
          selecting={checked.size > 0}
        >
          <DataListHead>
            <DataListCheck
              checked={all ? true : checked.size > 0 ? 'some' : false}
              label="All files"
              onChange={() => setChecked(all ? new Set() : new Set(FILES.map((file) => file.title)))}
            />
            <DataListColumn>Name</DataListColumn>
            <DataListColumn from="roomy">Collection</DataListColumn>
            <DataListColumn from="wide">Size</DataListColumn>
            <DataListColumn from="wide">Added</DataListColumn>
            <DataListColumn>In the knowledge</DataListColumn>
          </DataListHead>
          <DataListBody>
            {FILES.map((file, at) => (
              <DataListRow
                current={opened === file.title}
                key={file.title}
                muted={at === 4}
                progress={at === 2 ? 0.4 : at === 3 ? 'running' : undefined}
                selected={checked.has(file.title)}
              >
                <DataListCheck checked={checked.has(file.title)} label={file.title} onChange={() => toggle(file.title)} />
                <DataListName
                  detail={file.call}
                  leading={<IconTile icon={FileText} size="sm" />}
                  onClick={() => setOpened(file.title)}
                  title={file.title}
                />
                <DataListCell className="t-list-regular text-muted-foreground" from="roomy">{file.collection}</DataListCell>
                <DataListCell className="t-list-regular text-muted-foreground" from="wide">{file.size}</DataListCell>
                <DataListCell className="t-list-regular text-muted-foreground" from="wide">{file.added}</DataListCell>
                <DataListCell className="t-list-regular text-muted-foreground">
                  {file.knowledge ?? (
                    <Button data-list-action onClick={() => setMoved((count) => count + 1)} size="sm" variant="ghost">Add</Button>
                  )}
                </DataListCell>
              </DataListRow>
            ))}
          </DataListBody>
        </DataList>
        <SelectionBar
          clearLabel="Give the selection up"
          label={`${checked.size} selected`}
          onClear={() => setChecked(new Set())}
          open={checked.size > 0}
        >
          <SelectionBarAction data-selection-move onClick={() => setMoved((count) => count + 1)}>
            <FolderInput aria-hidden />
            Move
          </SelectionBarAction>
          <SelectionBarAction>
            <Trash2 aria-hidden />
            Delete
          </SelectionBarAction>
        </SelectionBar>
      </div>
      <p className="t-meta text-muted-foreground">
        Open: <span data-list-opened>{opened ?? 'nothing'}</span> · acted: <span data-list-acted>{moved}</span>
      </p>
    </Block>
  )
}

function WindowBlock() {
  const [open, setOpen] = useState(false)
  const [wide, setWide] = useState(false)
  const [full, setFull] = useState(false)
  const [asking, setAsking] = useState(false)
  const [askButton, setAskButton] = useState<HTMLButtonElement | null>(null)
  return (
    <Block name="window" title="Window">
      <div className="flex items-center gap-2">
        <Button
          data-window-trigger
          onClick={() => {
            setWide(false)
            setFull(false)
            setOpen(true)
          }}
          variant="outline"
        >
          Open the window
        </Button>
        <Button
          data-window-trigger-wide
          onClick={() => {
            setWide(true)
            setFull(false)
            setOpen(true)
          }}
          variant="outline"
        >
          Open the wide window
        </Button>
        <Button
          data-window-trigger-full
          onClick={() => {
            setFull(true)
            setOpen(true)
          }}
          variant="outline"
        >
          Open the window as large as the screen
        </Button>
      </div>
      <Window labelledBy="window-title" onClose={() => setOpen(false)} open={open} size={full ? 'full' : wide ? 'wide' : 'narrow'}>
        <div className="flex min-w-0 flex-1 flex-col gap-3 p-4">
          <div className="flex items-center justify-between gap-2">
            <WindowTitle id="window-title">A window</WindowTitle>
            <WindowDismiss label="Close the window" onClose={() => setOpen(false)} />
          </div>
          <Input aria-label="A field in the window" placeholder="A field in the window" />
          <div className="flex items-center gap-2">
            <Button data-window-ask onClick={() => setAsking(true)} ref={setAskButton} variant="outline">Ask</Button>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button data-window-menu variant="outline">A menu</Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start" data-window-menu-content>
                <DropdownMenuItem>An entry</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>
      </Window>
      <Dialog
        closeLabel="Close the question"
        onClose={() => setAsking(false)}
        open={asking}
        returnFocusTarget={askButton}
        title="A question"
      >
        <Button data-window-answer onClick={() => setAsking(false)}>Answer</Button>
      </Dialog>
    </Block>
  )
}

/** The base tone of the app on one page: text roles, controls, rows, a menu
 * and a window. */
function BuildingBlocks() {
  const [on, setOn] = useState(true)
  const [tab, setTab] = useState('open')
  const [segment, setSegment] = useState(0)
  return (
    <main className="mx-auto min-h-screen max-w-4xl bg-background px-6 pb-16 text-foreground">
      <h1 className="pt-6 t-section">Building blocks</h1>

      <Block name="text" title="Text roles">
        <ul className="flex flex-col gap-1.5">
          {TEXT_ROLES.map(([role, sample]) => (
            <li className="flex items-baseline gap-4" key={role}>
              <span className="w-28 shrink-0 t-mono text-muted-foreground">{role}</span>
              <span className={role} data-role={role}>{sample}</span>
            </li>
          ))}
        </ul>
      </Block>

      <Block name="buttons" title="Buttons">
        {BUTTON_SIZES.map((size) => (
          <div className="flex flex-wrap items-center gap-2" key={size}>
            {BUTTON_VARIANTS.map((variant) => (
              <Button data-block="button" data-size={size} data-variant={variant} key={variant} size={size} variant={variant}>
                {variant === 'default' ? <Plus /> : null}
                {variant === 'outline' ? <Download /> : null}
                {variant === 'destructive' ? <Trash2 /> : null}
                {variant}
              </Button>
            ))}
          </div>
        ))}
        <div className="flex items-center gap-2">
          <Button aria-label="Search" data-block="button" data-size="icon" data-variant="ghost" size="icon" variant="ghost">
            <Search />
          </Button>
          <Button aria-label="More" data-block="button" data-size="icon" data-variant="outline" size="icon" variant="outline">
            <MoreHorizontal />
          </Button>
          <Button data-block="button" data-size="default" data-variant="disabled" disabled>
            disabled
          </Button>
        </div>
      </Block>

      <Block name="fields" title="Fields">
        <div className="flex max-w-xl flex-col gap-2">
          <Input aria-label="Name" data-block="input" placeholder="A single line" />
          <Textarea aria-label="Note" data-block="textarea" placeholder="Several lines" />
          <div className="flex items-center gap-2">
            {(['default', 'toolbar', 'table'] as const).map((density) => (
              <Select defaultValue="recent" key={density}>
                <SelectTrigger aria-label={`Sort, ${density}`} className="w-40" data-block="select" data-density={density} density={density}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="recent">Recently added</SelectItem>
                  <SelectItem value="name">By name</SelectItem>
                </SelectContent>
              </Select>
            ))}
          </div>
        </div>
      </Block>

      <Block name="choices" title="Choices">
        <div className="flex flex-wrap items-center gap-6">
          <Switch aria-label="Off" checked={false} data-block="switch" data-state-name="off" />
          <Switch aria-label="On" checked={on} data-block="switch" data-state-name="on" onCheckedChange={setOn} />
          <Tabs onValueChange={setTab} value={tab}>
            <TabsList data-block="tabs">
              <TabsTrigger data-block="tab" value="open">Open</TabsTrigger>
              <TabsTrigger data-block="tab" value="done">Done</TabsTrigger>
            </TabsList>
          </Tabs>
          <div
            className="inqtrix-segmented"
            data-block="segmented"
            style={{ '--segment-count': 2, '--segment-index': segment } as CSSProperties}
          >
            {['A', 'B'].map((name, index) => (
              <button
                aria-pressed={segment === index}
                className="inqtrix-segmented-item t-label"
                key={name}
                onClick={() => setSegment(index)}
                type="button"
              >
                {name}
              </button>
            ))}
          </div>
        </div>
      </Block>

      <Block name="rows" title="Rows on every ground">
        <div className="grid grid-cols-3 gap-3">
          {GROUNDS.map(([ground, className]) => (
            <div className={`rounded-lg border border-border p-2 ${className}`} data-ground={ground} key={ground}>
              <ExplorerItemRow data-row="resting">
                <FileText className="icon-md shrink-0 text-muted-foreground" />
                <span className="ml-2 truncate t-list-regular">A resting row</span>
              </ExplorerItemRow>
              <ExplorerItemRow active data-row="chosen">
                <FileText className="icon-md shrink-0 text-muted-foreground" weight="fill" />
                <span className="ml-2 truncate t-list-regular">The chosen row</span>
              </ExplorerItemRow>
              <div data-row="actions">
                <ExplorerHistoryRow
                  actions={[
                    { icon: <Download className="icon-sm" />, label: 'Download', onSelect: () => undefined },
                    { icon: <Trash2 className="icon-sm" />, label: 'Delete', onSelect: () => undefined },
                  ]}
                  onSelect={() => undefined}
                  timeLabel="2 d"
                  title="A row whose long title reaches under its two actions"
                />
              </div>
            </div>
          ))}
        </div>
      </Block>

      <Block name="menu" title="Menu">
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button className="self-start" data-menu-trigger variant="outline">Open the menu</Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" data-block="menu">
            <DropdownMenuLabel data-menu-label>Document</DropdownMenuLabel>
            <DropdownMenuItem data-menu-item>
              <Download className="text-muted-foreground" />
              Download
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem className="text-destructive" data-menu-item>
              <Trash2 />
              Delete
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </Block>

      <LibraryBlock />

      <ListBlock />

      <WindowBlock />
    </main>
  )
}

createRoot(document.getElementById('root')!).render(
  <ThemeProvider><TooltipProvider><BuildingBlocks /></TooltipProvider></ThemeProvider>,
)
