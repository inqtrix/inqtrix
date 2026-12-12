import { createRoot } from 'react-dom/client'
import '@fontsource-variable/inter/index.css'

import * as icons from '@/components/icons'
import { ThemeProvider } from '@/theme/ThemeProvider'
import '@/styles/globals.css'

// Standalone frontend test entry; never imported by the production application.
const params = new URLSearchParams(window.location.search)
for (const key of ['theme', 'themePreset', 'contrastMode']) {
  const value = params.get(key)
  if (value) localStorage.setItem(`inqtrix.researchDesk.${key}`, value)
  else localStorage.removeItem(`inqtrix.researchDesk.${key}`)
}

/** Every icon of the app in its three tiers, chosen, large, and at the size nobody set. */
function IconSheet() {
  return (
    <main className="min-h-screen bg-background p-6 text-foreground">
      <h1 className="t-section">Icons</h1>
      <p className="mt-1 t-meta text-muted-foreground">
        12, 14 and 16 px, the chosen state, 24 px by its class, and 24 px without a size.
      </p>
      <ul className="mt-4 grid grid-cols-[repeat(auto-fill,minmax(11rem,1fr))] gap-2">
        {Object.entries(icons).map(([name, Icon]) => (
          <li
            className="flex flex-col gap-2 rounded-md border border-border bg-card p-3"
            data-icon-tile={name}
            key={name}
          >
            <span className="flex items-center gap-3">
              <Icon className="icon-xs" data-icon-size="xs" />
              <Icon className="icon-sm" data-icon-size="sm" />
              <Icon className="icon-md" data-icon-size="md" />
              <Icon className="icon-md text-brand" data-icon-size="chosen" weight="fill" />
              <Icon className="size-6" data-icon-size="lg" />
              <Icon data-icon-size="unset" />
            </span>
            <span className="truncate t-mono text-muted-foreground">{name}</span>
          </li>
        ))}
      </ul>
    </main>
  )
}

createRoot(document.getElementById('root')!).render(
  <ThemeProvider><IconSheet /></ThemeProvider>,
)
