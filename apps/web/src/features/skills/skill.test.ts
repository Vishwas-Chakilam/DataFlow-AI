import { describe, expect, it } from 'vitest'
import { readSkillFile, skillName, splitSkill } from './skill'

describe('skills', () => {
  it('splits a SKILL.md into the fields of the form', () => {
    expect(splitSkill('---\nname: a-b\ndescription: Checks: this. Use when needed.\nmetadata:\n  version: "1"\n---\n\n# Title\n\n---\nmore\n'))
      .toEqual({ name: 'a-b', description: 'Checks: this. Use when needed.', instructions: '# Title\n\n---\nmore' })
    expect(splitSkill('just text')).toEqual({ name: '', description: '', instructions: 'just text' })
  })
  it('turns what is typed into a valid name', () => {
    expect(skillName('Invoice Review')).toBe('invoice-review')
    expect(skillName('--Été 2__x')).toBe('t-2-x')
    expect(skillName('invoice-')).toBe('invoice-') // still typing
  })
  it('sends text as text and a zip as base64', async () => {
    expect(await readSkillFile(new File(['hello'], 'SKILL.md'))).toEqual({ skill_md: 'hello' })
    expect(await readSkillFile(new File([new Uint8Array(20_000).fill(255)], 'x.ZIP'))).toEqual({ zip_base64: btoa('\xff'.repeat(20_000)) })
  })
})
