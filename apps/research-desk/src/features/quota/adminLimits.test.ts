import { describe, expect, it } from 'vitest'

import {
  effectiveLimit,
  GIB,
  QUOTA_DEFAULT_USER_ID,
  scarcestDimension,
  seedQuotaAdminSnapshot,
  standardLimit,
  subjectStatus,
  withQuotaLimit,
  withQuotaUsageReset,
  type QuotaAdminSnapshot,
} from './admin'

// The question: does the list say which limit holds the way the server
// resolves it, and does the demo, which has no server, work a change into
// what it shows the same way: a person's own limit, the one for all, a new
// person, a month's count set back?

const NOW = Math.floor(Date.UTC(2026, 10, 1) / 1000)
const seed = () => seedQuotaAdminSnapshot(NOW)
const person = (snapshot: QuotaAdminSnapshot, name: string) => (
  snapshot.subjects.find((subject) => subject.display_name === name)!
)

describe('the limit that holds', () => {
  const bounds = {
    ceilings: { runs: 500, stored_bytes: 0 },
    env_defaults: { runs: 200, stored_bytes: 2 * GIB },
    tenant_default: { runs: null, stored_bytes: null },
  }

  it('is the installation\'s where nothing else is set', () => {
    expect(standardLimit(bounds, 'runs')).toBe(200)
    expect(effectiveLimit(bounds, 'runs', null)).toBe(200)
  })

  it('is the one for all before the installation\'s, and a person\'s own before both', () => {
    const forAll = { ...bounds, tenant_default: { ...bounds.tenant_default, runs: 300 } }
    expect(standardLimit(forAll, 'runs')).toBe(300)
    expect(effectiveLimit(forAll, 'runs', null)).toBe(300)
    expect(effectiveLimit(forAll, 'runs', 120)).toBe(120)
  })

  it('never exceeds the installation\'s ceiling, not even when set to unlimited', () => {
    expect(effectiveLimit(bounds, 'runs', 900)).toBe(500)
    expect(effectiveLimit(bounds, 'runs', 0)).toBe(500)
  })

  it('is none where unlimited is chosen and no ceiling caps it', () => {
    expect(effectiveLimit(bounds, 'stored_bytes', 0)).toBeNull()
    expect(effectiveLimit({ ...bounds, env_defaults: { ...bounds.env_defaults, stored_bytes: 0 } }, 'stored_bytes', null)).toBeNull()
  })
})

describe('the value a person is closest to the limit in', () => {
  const snapshot = seed()

  it('is the one with the highest share', () => {
    // Ines: runs 320 of 400 (0.8), LLM tokens 4.6M of 5M (0.92).
    expect(scarcestDimension(person(snapshot, 'Ines Adesina'), snapshot.dimensions)).toBe('llm_tokens')
    // Tomas has used all his runs.
    expect(scarcestDimension(person(snapshot, 'Tomas Berg'), snapshot.dimensions)).toBe('runs')
  })

  it('is none where nothing is limited', () => {
    const free = { ...person(snapshot, 'Olga Owner'), dimensions: { runs: { limit: null, override: 0, period_start: NOW, used: 12 } } }
    expect(scarcestDimension(free, snapshot.dimensions)).toBeNull()
  })
})

describe('a limit set in the demo', () => {
  it('becomes the person\'s own limit and the limit that holds for them', () => {
    const next = withQuotaLimit(seed(), person(seed(), 'Olga Owner').user_id, 'runs', 150)
    expect(person(next, 'Olga Owner').dimensions.runs).toMatchObject({ limit: 150, override: 150, used: 142 })
    expect(subjectStatus(person(next, 'Olga Owner'), next).custom).toBe(true)
    // Nobody else is touched.
    expect(person(next, 'Tomas Berg').dimensions.runs).toMatchObject({ limit: 200, override: null })
  })

  it('is capped by the installation\'s ceiling', () => {
    const next = withQuotaLimit(seed(), person(seed(), 'Olga Owner').user_id, 'runs', 900)
    expect(person(next, 'Olga Owner').dimensions.runs).toMatchObject({ limit: 500, override: 900 })
  })

  it('dropped again leaves the limit for all', () => {
    const ines = person(seed(), 'Ines Adesina').user_id
    const next = withQuotaLimit(seed(), ines, 'runs', null)
    expect(person(next, 'Ines Adesina').dimensions.runs).toMatchObject({ limit: 200, override: null })
    // Her other own limit stays.
    expect(person(next, 'Ines Adesina').dimensions.stored_bytes.override).toBe(3 * GIB)
  })

  it('for all reaches everyone without a limit of their own', () => {
    const next = withQuotaLimit(seed(), QUOTA_DEFAULT_USER_ID, 'runs', 300)
    expect(next.tenant_default.runs).toBe(300)
    expect(person(next, 'Olga Owner').dimensions.runs.limit).toBe(300)
    expect(person(next, 'Tomas Berg').dimensions.runs.limit).toBe(300)
    // Tomas had used all 200: with 300 he has room again.
    expect(subjectStatus(person(next, 'Tomas Berg'), next).exhausted).toBe(false)
    // Ines keeps her own 400.
    expect(person(next, 'Ines Adesina').dimensions.runs).toMatchObject({ limit: 400, override: 400 })
    expect(next.subjects.some((subject) => subject.user_id === QUOTA_DEFAULT_USER_ID)).toBe(false)
  })

  it('brings a person into the list who was not in it', () => {
    const mara = { display_name: 'Mara Lindqvist', email: 'mara.lindqvist@example.com', user_id: 'usr_mara' }
    const next = withQuotaLimit(seed(), mara.user_id, 'llm_tokens', 1_000_000, mara)
    const row = person(next, 'Mara Lindqvist')
    expect(next.subjects).toHaveLength(4)
    expect(row.email).toBe('mara.lindqvist@example.com')
    expect(row.dimensions.llm_tokens).toMatchObject({ limit: 1_000_000, override: 1_000_000, used: 0 })
    // The values she has no limit of her own for follow the one for all.
    expect(row.dimensions.runs).toMatchObject({ limit: 200, override: null, used: 0 })
    expect(Object.keys(row.dimensions).sort()).toEqual([...next.dimensions].sort())
  })

  it('for somebody unknown changes nothing where nobody says who they are', () => {
    const next = withQuotaLimit(seed(), 'usr_unknown', 'runs', 10)
    expect(next.subjects.map((subject) => subject.user_id)).toEqual(seed().subjects.map((subject) => subject.user_id))
  })

  it('does not change the snapshot it started from', () => {
    const before = seed()
    withQuotaLimit(before, QUOTA_DEFAULT_USER_ID, 'runs', 300)
    expect(before).toEqual(seed())
  })
})

describe('a month\'s count set back in the demo', () => {
  it('starts the named values of one person at nothing and leaves the rest', () => {
    const tomas = person(seed(), 'Tomas Berg').user_id
    const next = withQuotaUsageReset(seed(), tomas, ['runs', 'llm_tokens', 'embedding_tokens'])
    expect(person(next, 'Tomas Berg').dimensions.runs.used).toBe(0)
    expect(person(next, 'Tomas Berg').dimensions.llm_tokens.used).toBe(0)
    // What is stored stays stored.
    expect(person(next, 'Tomas Berg').dimensions.stored_bytes.used).toBe(420_000_000)
    expect(subjectStatus(person(next, 'Tomas Berg'), next).exhausted).toBe(false)
    expect(person(next, 'Olga Owner').dimensions.runs.used).toBe(142)
  })
})
