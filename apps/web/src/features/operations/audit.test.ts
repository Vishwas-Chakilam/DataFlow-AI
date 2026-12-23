import { describe, expect, it } from 'vitest'
import { actionWord, auditDetail, objectLink } from './audit'

const entry = (detail: Record<string, unknown>) => ({ id: 1, action: 'x', actor: null, object_type: 'run', object_id: 'r', created_at: '', detail })

describe('audit log', () => {
  it('has words for actions, and a readable fallback', () => {
    expect(actionWord('run.command.cancel')).toBe('Asked to stop a run')
    expect(actionWord('memory.store_added')).toBe('Agreed to use an outside memory store')
    expect(actionWord('policy.changed_now')).toBe('Policy changed now')
  })
  it('keeps what a person can use and leaves out IDs and digests', () => {
    expect(auditDetail(entry({ node_id: 'train', op_key: 'abc', status: 'pass' }), (id) => id.toUpperCase())).toBe('TRAIN')
    expect(auditDetail(entry({ name: 'invoice-review', version: 2 }), String)).toBe('invoice-review')
    expect(auditDetail(entry({ digest: 'a', previous: 'a', fallback: null }), String)).toBe('No change')
    expect(auditDetail(entry({ scan: null, error_code: 'checksum_mismatch' }), String)).toMatch(/checksum/)
  })
  it('says what changed about a person or the rules', () => {
    expect(auditDetail({ ...entry({ role: 'reviewer', can_access_raw: false, disabled: true }), action: 'member.change' }, String)).toBe('Reviewer. Raw data off. Account turned off')
    expect(auditDetail({ ...entry({ allow_training: false }), action: 'organization.policy' }, String)).toBe('Train models: not allowed')
    expect(auditDetail(entry({ seconds: 30 }), String)).toBe('For 30 s')
  })
  it('links only to things with a page', () => {
    expect(objectLink(entry({}))).toBe('/runs/r')
    expect(objectLink({ ...entry({}), object_type: 'artifact' })).toBeNull()
  })
})
