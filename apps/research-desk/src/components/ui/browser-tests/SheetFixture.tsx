import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import '@fontsource-variable/inter/index.css'

import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { Sheet, SheetBeside, SheetBody, SheetFoot, SheetHead, SheetLayout, SheetTitle } from '@/components/ui/sheet'
import { TooltipProvider } from '@/components/ui/tooltip'
import { ThemeProvider } from '@/theme/ThemeProvider'
import '@/styles/globals.css'

// Standalone frontend test entry; never imported by the production application.
const params = new URLSearchParams(window.location.search)
for (const key of ['theme', 'themePreset', 'contrastMode']) {
  const value = params.get(key)
  if (value) localStorage.setItem(`inqtrix.researchDesk.${key}`, value)
  else localStorage.removeItem(`inqtrix.researchDesk.${key}`)
}

const THINGS = ['Briefing', 'Editor', 'Glossary', 'Talking points'] as const

/** A gallery of things and the sheet one of them opens in, with what may
 * open in a sheet: a field, a menu and a dialog. */
function SheetPlace() {
  const [opened, setOpened] = useState<string | null>(null)
  const [asking, setAsking] = useState(false)
  const [askButton, setAskButton] = useState<HTMLButtonElement | null>(null)
  const close = () => setOpened(null)
  return (
    <SheetLayout className="h-dvh bg-background text-foreground">
      <SheetBeside className="flex flex-col gap-3 overflow-y-auto p-4" data-beside>
        <h1 className="t-title">Things</h1>
        <Input aria-label="Search the things" placeholder="Search the things" />
        <ul className="grid grid-cols-[repeat(auto-fill,minmax(15.625rem,1fr))] gap-3">
          {THINGS.map((thing) => (
            <li key={thing}>
              <Button
                aria-pressed={opened === thing}
                className="w-full justify-start"
                data-thing={thing}
                onClick={() => setOpened(thing)}
                variant="outline"
              >
                {thing}
              </Button>
            </li>
          ))}
        </ul>
      </SheetBeside>
      <Sheet
        labelledBy="sheet-title"
        name="fixture"
        onClose={close}
        open={opened !== null}
        resizeLabel="Resize the sheet"
        subject={opened ?? undefined}
      >
        <SheetHead backLabel="Back to the things" closeLabel="Close the sheet" onClose={close}>
          <SheetTitle id="sheet-title">{opened}</SheetTitle>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button data-sheet-menu variant="ghost">More</Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" data-sheet-menu-content>
              <DropdownMenuItem>An entry</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </SheetHead>
        <SheetBody className="flex flex-col gap-3">
          <Input aria-label="A field in the sheet" defaultValue={opened ?? ''} key={opened} />
          <Button className="self-start" data-sheet-ask onClick={() => setAsking(true)} ref={setAskButton} variant="outline">
            Ask
          </Button>
        </SheetBody>
        <SheetFoot>
          <span className="t-meta text-muted-foreground">Saved</span>
          <Button className="ml-auto" data-sheet-save>Save</Button>
        </SheetFoot>
      </Sheet>
      <Dialog
        closeLabel="Close the question"
        onClose={() => setAsking(false)}
        open={asking}
        returnFocusTarget={askButton}
        title="A question"
      >
        <Button data-sheet-answer onClick={() => setAsking(false)}>Answer</Button>
      </Dialog>
    </SheetLayout>
  )
}

createRoot(document.getElementById('root')!).render(
  <ThemeProvider>
    <TooltipProvider>
      <SheetPlace />
    </TooltipProvider>
  </ThemeProvider>,
)
