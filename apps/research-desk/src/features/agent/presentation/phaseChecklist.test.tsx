import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { RunPhaseEntry } from '@/features/researchRuns'
import { translations } from '@/i18n/translations'
import { PUBLISHED_WORKFLOWS } from '../eventCatalog.fixture'
import type { AgentRunRecord } from '../model'
import { progressKey } from '../progress'
import { PhaseChecklist, phaseRows, registerWorkflowPhases, workflowPhases } from './phaseChecklist'

const localeState = vi.hoisted(() => ({ locale: 'de' as 'de' | 'en' }))

vi.mock('@/i18n/LocaleProvider', () => ({
  useLocale: () => ({ locale: localeState.locale, t: translations[localeState.locale] }),
}))

beforeEach(() => registerWorkflowPhases(PUBLISHED_WORKFLOWS))
afterEach(() => {
  registerWorkflowPhases(undefined)
  localeState.locale = 'de'
})

function reported(phaseId: string, state: RunPhaseEntry['state'], openedSeq?: number) {
  return { phase_id: phaseId, state, ...(openedSeq !== undefined ? { openedSeq } : {}) }
}

type ChecklistRun = Pick<AgentRunRecord, 'mode' | 'phases' | 'status'>

function items(run: ChecklistRun): { current: boolean; text: string }[] {
  const markup = renderToStaticMarkup(<PhaseChecklist run={run} />)
  return [...markup.matchAll(/<li([^>]*)>(.*?)<\/li>/g)].map(([, attributes, body]) => ({
    current: attributes.includes('aria-current="step"'),
    text: body.replace(/<[^>]+>/g, ''),
  }))
}

describe('the phase list of a run', () => {
  it('names each phase in its tense and lets two phases run at once', () => {
    const run: ChecklistRun = {
      mode: 'agent_kernel',
      status: 'running',
      phases: [reported('research', 'done', 2), reported('read_evidence', 'active', 4), reported('write', 'active', 6)],
    }

    expect(items(run)).toEqual([
      { current: false, text: 'Quellen gesucht' },
      { current: false, text: 'Liest Belege' },
      // The phase opened last is the current step; the other running one says its state in words.
      { current: true, text: 'Schreibt die Antwort' },
      { current: false, text: 'Antwort prüfen' },
      { current: false, text: 'Antwort überarbeiten' },
    ])
    localeState.locale = 'en'
    expect(items(run).map((item) => item.text)).toEqual([
      'Sources searched',
      'Reading evidence',
      'Writing the answer',
      'Review the answer',
      'Revise the answer',
    ])
  })

  it('folds away an optional phase the run left out, once a required phase after it began or the run ended', () => {
    const running: ChecklistRun = { mode: 'agent_kernel', status: 'running', phases: [reported('write', 'active', 3)] }
    expect(phaseRows(workflowPhases('agent_kernel'), running.phases, running.status).map((row) => row.phaseId))
      .toEqual(['write', 'review', 'revise'])

    const ended: ChecklistRun = {
      mode: 'agent_kernel',
      status: 'completed',
      phases: [reported('research', 'done', 1), reported('write', 'done', 3)],
    }
    expect(items(ended).map((item) => item.text)).toEqual(['Quellen gesucht', 'Antwort geschrieben'])
  })

  it('says a phase the run stopped in was stopped, and never that it failed', () => {
    const stopped: ChecklistRun = {
      mode: 'agent_kernel',
      status: 'cancelled',
      phases: [reported('research', 'active', 1)],
    }

    expect(items(stopped).map((item) => item.text)).toEqual(['Quellen suchen · gestoppt', 'Antwort schreiben'])
  })

  it('says a phase its row ended stopped was stopped, before the run itself says it ended', () => {
    // The row of the stop comes before the end of the run; where none
    // comes, the run's status says it (above).
    const stopping: ChecklistRun = {
      mode: 'agent_kernel',
      status: 'running',
      phases: [reported('research', 'done', 1), reported('write', 'stopped', 3)],
    }

    expect(items(stopping)).toEqual([
      { current: false, text: 'Quellen gesucht' },
      { current: false, text: 'Antwort schreiben · gestoppt' },
      { current: false, text: 'Antwort prüfen' },
      { current: false, text: 'Antwort überarbeiten' },
    ])
  })

  it('shows the phases a knowledge run reports, a further round of retrieval included', () => {
    const knowledge: ChecklistRun = {
      mode: 'knowledge',
      status: 'running',
      phases: [reported('retrieve', 'done', 5), reported('gate', 'done', 6), reported('answer', 'active', 7)],
    }

    expect(items(knowledge).map((item) => item.text)).toEqual([
      'Wissen durchsucht',
      'Belege geprüft',
      'Schreibt die Antwort',
    ])
  })

  it('counts a running phase from its newest frame, and a phase that ended from its stored row', () => {
    const phaseFrame = (phaseId: string, done: number, total: number) => ({
      [progressKey('run_phases', 'phase', phaseId)]: {
        runId: 'run_phases', scope: 'phase', scopeId: phaseId, epoch: 'seg_1|1', seq: 3, open: true,
        frame: { done, total, facts: {}, latest: [] },
      },
    })
    const run: ChecklistRun & Pick<AgentRunRecord, 'progress' | 'runId'> = {
      mode: 'agent_kernel',
      status: 'running',
      runId: 'run_phases',
      phases: [
        { ...reported('research', 'done', 1), count: 4, total: 4 },
        { ...reported('read_evidence', 'active', 2), count: 1, total: 5 },
      ],
      // The frame of the ended phase came before its stored end: it no longer counts.
      progress: { ...phaseFrame('research', 3, 4), ...phaseFrame('read_evidence', 3, 6) },
    }

    expect(phaseRows(workflowPhases('agent_kernel'), run.phases, run.status, run)
      .filter((row) => row.count !== undefined)
      .map((row) => [row.phaseId, row.count, row.total]))
      .toEqual([['research', 4, 4], ['read_evidence', 3, 6]])
    expect(items(run).map((item) => item.text)).toContain('Liest Belege · 3/6')
  })

  it('shows nothing for a workflow that declares no phases', () => {
    expect(renderToStaticMarkup(<PhaseChecklist run={{ mode: 'direct_llm', status: 'running', phases: [] }} />))
      .toBe('')
  })
})
