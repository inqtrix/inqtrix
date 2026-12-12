import { describe, expect, it } from 'vitest'

import { payloadFromSkill } from './skillLibrary'
import { DEMO_SKILLS } from './demoSkills'
import { demoSavedSkill } from './useSkillsApi'

describe('the skills of the demo', () => {
  it('hold an own skill another user saved last, so its notice shows without a server', () => {
    expect(DEMO_SKILLS.some((skill) => skill.access.mode === 'owner' && skill.last_editor === 'other_user')).toBe(true)
  })

  it('make every save in the demo the owner\'s own version, as the server does', () => {
    const other = DEMO_SKILLS.find((skill) => skill.last_editor === 'other_user')
    if (!other) throw new Error('the demo holds no skill another user saved')
    const saved = demoSavedSkill(other, payloadFromSkill(other), 100)
    expect(saved.last_editor).toBe('owner')
    expect(saved.revision).toBe(other.revision + 1)
    expect(saved.updated_at).toBe(100)
  })
})
