import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { AgentPulseTrack } from './AgentPulseTrack'
import { PUBLISHED_WORKFLOWS } from './eventCatalog.fixture'
import type { AgentRunRecord } from './model'
import { registerWorkflowPhases } from './presentation/phaseChecklist'

beforeEach(() => registerWorkflowPhases(PUBLISHED_WORKFLOWS))
afterEach(() => registerWorkflowPhases(undefined))

type TrackRun = Pick<AgentRunRecord, 'mode' | 'phases' | 'status' | 'children'>

/** The stations the track draws, each by its dot (lit or pale), and the halos of the running ones. */
function stations(run: TrackRun): { dots: string[]; rings: number } {
  const markup = renderToStaticMarkup(createElement(AgentPulseTrack, { run }))
  return {
    dots: [...markup.matchAll(/<span class="rounded-full ([^"]*)"/g)].map(([, classes]) => (
      classes.includes('bg-brand') ? 'lit' : 'pale'
    )),
    rings: [...markup.matchAll(/inqtrix-active-node-ring /g)].length,
  }
}

describe('the pulse track', () => {
  it('draws the phases of the run as its stations, several running at once', () => {
    const run: TrackRun = {
      mode: 'agent_kernel',
      children: {},
      status: 'running',
      phases: [
        { phase_id: 'research', state: 'done', openedSeq: 1 },
        { phase_id: 'read_evidence', state: 'active', openedSeq: 3 },
        { phase_id: 'write', state: 'active', openedSeq: 5 },
      ],
    }

    // research done, two running (each with its halo), review and revise to come.
    expect(stations(run)).toEqual({ dots: ['lit', 'lit', 'lit', 'pale', 'pale'], rings: 2 })
  })

  it('draws nothing for a workflow that declares no phases', () => {
    expect(renderToStaticMarkup(createElement(AgentPulseTrack, { run: { mode: 'direct_llm', status: 'running', children: {} } })))
      .toBe('')
  })
})
