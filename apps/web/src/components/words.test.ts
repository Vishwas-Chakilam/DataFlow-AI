import { describe, expect, it } from 'vitest'
import type { Role } from '../api/types'
import { canAdminister, canAudit, canBuild, canEdit, canReview, ROLE } from './words'

const who = (may: (role: Role) => boolean) => (Object.keys(ROLE) as Role[]).filter(may)

describe('roles', () => {
  it('match the groups the server enforces', () => {
    expect(who(canEdit)).toEqual(['analyst', 'reviewer', 'developer', 'admin'])
    expect(who(canReview)).toEqual(['reviewer', 'admin'])
    expect(who(canBuild)).toEqual(['developer', 'admin'])
    expect(who(canAudit)).toEqual(['reviewer', 'developer', 'admin'])
    expect(who(canAdminister)).toEqual(['admin'])
  })
})
