import { beforeEach, describe, expect, it, vi } from 'vitest'

import { openResearch } from '@/features/deepResearch/openResearch'
import { setStartMode, startMode } from '@/features/deepResearch/startMode'
import { takePlaceRequest, type PlaceRequest } from '../placeRequest'
import { openAt } from './openAt'

vi.mock('@/features/deepResearch/openResearch', () => ({ openResearch: vi.fn() }))

const shell = () => ({ selectSession: vi.fn(), showView: vi.fn() })

// The question: does "open this there" hand each thing to the keeper its
// place reads it from, and show the place, whoever asks?
describe('openAt', () => {
  beforeEach(() => {
    vi.mocked(openResearch).mockClear()
    setStartMode('conversation')
  })

  it('shows a place as it is', () => {
    const own = shell()
    openAt({ place: 'prompt-library' }, own)
    expect(own.showView).toHaveBeenCalledWith('prompt-library')
    expect(own.selectSession).not.toHaveBeenCalled()
    expect(openResearch).not.toHaveBeenCalled()
  })

  it('opens a session of the Agent Desk without changing what a new one starts', () => {
    const own = shell()
    setStartMode('research')
    openAt({ place: 'agent', session: 'session-1' }, own)
    expect(own.selectSession).toHaveBeenCalledWith('session-1')
    expect(own.showView).toHaveBeenCalledWith('agent')
    expect(startMode()).toBe('research')
  })

  it('begins a new session of the kind asked for', () => {
    const own = shell()
    openAt({ place: 'agent', session: null, start: 'research' }, own)
    expect(own.selectSession).toHaveBeenCalledWith(null)
    expect(startMode()).toBe('research')
  })

  it('opens a research on its page under Deep Research', () => {
    const own = shell()
    openAt({ place: 'deep-research', research: 'run-1' }, own)
    expect(openResearch).toHaveBeenCalledWith('run-1')
    expect(own.showView).toHaveBeenCalledWith('deep-research')
  })

  it('asks a place of the library to show a thing in its sheet', () => {
    const own = shell()
    const request: PlaceRequest = { key: 'brief', kind: 'template' }
    openAt({ place: 'prompt-library', request }, own)
    expect(takePlaceRequest('prompt-library', request)).toBe(true)
    expect(own.showView).toHaveBeenCalledWith('prompt-library')
  })
})
