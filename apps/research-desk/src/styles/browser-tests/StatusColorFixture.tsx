import { createRoot } from 'react-dom/client'
import '@fontsource-variable/inter/index.css'

import { Button } from '@/components/ui/button'
import { toneBadge, toneText, type MentionTone } from '@/lib/tone'
import { ThemeProvider } from '@/theme/ThemeProvider'
import '@/styles/globals.css'

// Standalone frontend test entry; never imported by the production application.
const params = new URLSearchParams(window.location.search)
for (const key of ['theme', 'themePreset', 'contrastMode']) {
  const value = params.get(key)
  if (value) localStorage.setItem(`inqtrix.researchDesk.${key}`, value)
  else localStorage.removeItem(`inqtrix.researchDesk.${key}`)
}

const TONES: readonly MentionTone[] = ['brand', 'success', 'warning', 'file']

/** Each status colour in the roles the app uses it in: as text on the page,
 * as text on its own pale surface, and as a fill that carries text. */
function StatusColours() {
  return (
    <main className="min-h-screen space-y-4 bg-background p-6 text-foreground">
      <h1 className="t-section">Status colours</h1>
      <ul className="space-y-2">
        {TONES.map((tone) => (
          <li className="flex items-center gap-3" data-status={tone} key={tone}>
            <span className={`t-meta ${toneText[tone]}`} data-status-role="text">Text in {tone}</span>
            <span className={`rounded-md border px-2 py-1 t-meta ${toneBadge[tone]}`} data-status-role="surface">
              {tone} on its pale surface
            </span>
          </li>
        ))}
        <li className="flex flex-wrap items-center gap-3" data-status="destructive">
          <span className="t-meta text-destructive" data-status-role="text">Text in destructive</span>
          <span
            className="rounded-md border border-destructive/25 bg-destructive-subtle px-2 py-1 t-meta text-destructive"
            data-status-role="surface"
          >
            destructive on its pale surface
          </span>
          <Button data-status-role="fill" size="sm" variant="destructive">Delete</Button>
        </li>
        <li className="flex items-center gap-3" data-status="brand-fill">
          <span className="rounded-md bg-brand px-2 py-1 t-meta text-brand-foreground" data-status-role="fill">
            Text on the brand fill
          </span>
        </li>
      </ul>
    </main>
  )
}

createRoot(document.getElementById('root')!).render(
  <ThemeProvider><StatusColours /></ThemeProvider>,
)
