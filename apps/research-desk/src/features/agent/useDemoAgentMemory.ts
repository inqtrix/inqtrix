import { useMemo, useState } from 'react'

import type { AgentFeedbackWire, AgentMemoryWire } from '@/api/inqtrixClient'
import type { Locale } from '@/i18n/translations'
import type { AgentMemoryHandle } from './useAgentMemory'

/** A visit to the demo starts with a saved preference and a suggestion. */
export function useDemoAgentMemory(locale: Locale): Omit<AgentMemoryHandle, 'refresh'> {
  const [searchQuery, setSearchQuery] = useState('')
  const [feedback, setFeedback] = useState<AgentFeedbackWire[]>([])
  const [saved, setSaved] = useState<AgentMemoryWire[]>(() => [sampleMemory(
    'demo-summary', 'demo-report',
    locale === 'de' ? 'Beginne Berichte mit einem kurzen Fazit.' : 'Start reports with a brief summary.',
  )])
  const [suggestion, setSuggestion] = useState<AgentMemoryWire | null>(() => sampleMemory(
    'demo-tables', 'demo-comparison',
    locale === 'de' ? 'Zeige Vergleiche als Tabelle.' : 'Show comparisons as tables.',
  ))
  const memories = useMemo(() => {
    const term = searchQuery.trim().toLowerCase()
    return term ? saved.filter(item => item.content.toLowerCase().includes(term)) : saved
  }, [saved, searchQuery])
  return {
    status: { available: true, durable: false, principal_eligible: true, provider: 'Demo', mode: 'candidate_only' },
    error: null, loading: false, searchQuery, setSearchQuery, memories, feedback,
    candidates: suggestion ? [{
      ...suggestion, status: 'pending', memory_id: '',
      created_at: Date.parse(suggestion.created_at) / 1000, updated_at: Date.parse(suggestion.updated_at) / 1000,
      reason: locale === 'de' ? 'Wiederkehrender Formatwunsch' : 'Recurring format preference',
    }] : [],
    acceptCandidate: async id => {
      if (suggestion?.id !== id) return
      setSaved(items => [...items, suggestion])
      setSuggestion(null)
    },
    rejectCandidate: async () => setSuggestion(null),
    updateMemory: async memory => setSaved(items => items.map(item => item.id === memory.id ? memory : item)),
    deleteMemory: async id => setSaved(items => items.filter(item => item.id !== id)),
    clearAll: async () => setSaved([]),
    submitFeedback: async (memory, value) => {
      const entry = {
        id: crypto.randomUUID(), memory_id: memory.id, run_id: memory.source_run_id,
        feedback: value, reason: '', created_at: Date.now() / 1000,
      }
      setFeedback(items => [entry, ...items])
    },
  }
}

function sampleMemory(id: string, run: string, content: string): AgentMemoryWire {
  const now = new Date().toISOString()
  return {
    id, content, source_run_id: run, category: 'preference', scope: 'user',
    created_at: now, updated_at: now, metadata: {}, confidence: 1,
  }
}
