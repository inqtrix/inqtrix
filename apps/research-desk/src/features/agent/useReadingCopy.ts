import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import type { CanvasSaveRegistry } from './canvas/saveRegistry'

import { exportAgentRunArtifact, type ClientOptions } from '@/api/inqtrixClient'
import { withAiDisclosure } from '@/lib/aiDisclosure'
import { copyTextToClipboard } from '@/lib/clipboard'
import { useLocale } from '@/i18n/LocaleProvider'
import type { AgentArtifactRecord } from './model'

export type ExportSource = {
  runId: string
  artifact: Pick<AgentArtifactRecord, 'artifactId' | 'revision'>
  options: ClientOptions
}

/** Start the clipboard operation in the activation that requested the
 * export. A supported ClipboardItem can await its payload after the click. */
const idle = () => () => {}

export function useReadingCopy(registry?: CanvasSaveRegistry, artifactId?: string) {
  const blocked = useSyncExternalStore(
    registry?.subscribe ?? idle,
    () => Boolean(artifactId && registry?.hasDraft(artifactId)),
    () => false,
  )
  const { t, locale } = useLocale()
  const [state, setState] = useState<'idle' | 'copying' | 'copied' | 'failed'>('idle')
  const timer = useRef<number | undefined>(undefined)
  const pending = useRef(false)
  useEffect(() => () => window.clearTimeout(timer.current), [])

  const copy = async (local: string, remote?: ExportSource) => {
    if (pending.current || blocked) return
    pending.current = true
    window.clearTimeout(timer.current)
    setState('copying')
    const disclose = (value: string) => withAiDisclosure(value, t.aiTransparency.exportNotice)
    try {
      const result = remote
        ? exportAgentRunArtifact(remote.runId, remote.artifact.artifactId, {
          target: 'markdown', expected_revision: remote.artifact.revision, language: locale,
        }, remote.options).then(data => {
          if (data.revision !== remote.artifact.revision || typeof data.content_markdown !== 'string') {
            throw new Error('Unconfirmed artifact revision')
          }
          return disclose(data.content_markdown)
        })
        : disclose(local)
      if (!await copyTextToClipboard(result)) throw new Error('Clipboard unavailable')
      setState('copied')
      timer.current = window.setTimeout(() => setState('idle'), 1500)
    } catch {
      setState('failed')
    } finally {
      pending.current = false
    }
  }

  return { copy, state, blocked, message: state === 'failed' ? t.agent.canvas.copyFailed
    : state === 'copied' ? t.chat.copiedSelection : '' }
}
