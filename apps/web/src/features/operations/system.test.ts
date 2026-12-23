import { describe, expect, it } from 'vitest'
import type { ActivityView, Alert, SystemView } from '../../api/types'
import { alertText, failureRows, verdict } from './system'

const T = '2026-03-10T12:30:00Z'
const system = (more = {}) => ({
  server_time: T, checked_at: '2026-03-10T12:29:50Z', late: false, temporal: 'open',
  components: [{ component: 'database', state: 'ok', reason: null }, { component: 'scanner', state: 'off', reason: null }],
  queues: [{ queue: 'train', state: 'ok' }], ...more,
}) as unknown as SystemView
const alert = (kind: string, subject: string, detail: object) => ({ id: 'x', kind, subject, detail, opened_at: T, last_seen_at: T, resolved_at: null }) as unknown as Alert

describe('what the System page says first', () => {
  it('is content when everything that is turned on works', () => expect(verdict(system()).tone).toBe('good'))
  it('never calls old or missing measurements healthy', () => {
    expect(verdict(system({ late: true, checked_at: '2026-03-10T12:20:00Z' }))).toMatchObject({ tone: 'attention', text: expect.stringContaining('10 min 00 s ago') })
    expect(verdict(system({ checked_at: null })).text).toMatch(/^Nothing has been measured/)
  })
  it('names the parts and the lines of work that stopped', () => {
    const { text } = verdict(system({ components: [{ component: 'storage', state: 'down', reason: 'no_answer' }], queues: [{ queue: 'train', state: 'down' }] }))
    expect(text).toMatch(/^2 parts are not working: File storage, Workers for training and export\./)
  })
  it('says what a stopped connector means for imports', () => {
    expect(verdict(system({ queues: [{ queue: 'connect', state: 'down' }] })).text).toMatch(/Workers for reading connected data stores\. .*imports that wait too long fail with a reason/)
    expect(verdict(system({ queues: [{ queue: 'connect', state: 'off' }] })).tone).toBe('good')
  })
  it('says what goes on without the memory service, and what does not without Luna’s services', () => {
    expect(verdict(system({ queues: [{ queue: 'memory', state: 'down' }] })).text).toMatch(/Workers for keeping memories searchable\. .*Runs continue without/)
    expect(verdict(system({ queues: [{ queue: 'tools', state: 'down' }] })).text).toMatch(/cannot answer questions/)
  })
})

describe('alerts in words', () => {
  it('leads from a stuck run to its timeline', () => {
    expect(alertText(alert('stuck_work', 'run-1', { what: 'run', since: '2026-03-10T11:30:00Z' }))).toMatchObject({ text: 'A run has not moved for 1 h 00 min.', run: 'run-1' })
  })
  it('gives figures for every other rule', () => {
    expect(alertText(alert('stuck_work', 'files', { what: 'files', count: 2, since: '2026-03-10T12:00:00Z' })).text).toBe('2 files still being checked, the oldest for 30 min 00 s.')
    expect(alertText(alert('stuck_work', 'imports', { what: 'imports', count: 1, since: '2026-03-10T11:30:00Z' })).text).toBe('1 import still not finished, the oldest after 1 h 00 min.')
    expect(alertText(alert('repeated_failures', 'storage_unavailable', { count: 4 })).text).toBe('Storage could not be reached, 4 times in 24 hours.')
    expect(alertText(alert('component_down', 'queue.train', { since: '2026-03-10T12:20:00Z', reason: 'no_worker' })).text).toBe('Workers for training and export: no worker is asking for this work, for 10 min 00 s.')
    expect(alertText(alert('disk_low', 'storage', { free: 5 * 1024 ** 3, total: 100 * 1024 ** 3 })).text).toBe('5 GB of 100 GB free (5%).')
    expect(alertText(alert('old_signatures', 'scanner', { published: '2026-03-01T12:30:00Z' })).text).toContain('9 days before')
  })
})

describe('failures over time', () => {
  const view = (more: object) => ({ days: 7, step: 'day', until: T, failures: [], ...more }) as unknown as ActivityView
  it('keeps days without failures, and puts the most frequent reason first', () => {
    const { starts, rows, most } = failureRows(view({ failures: [
      { at: '2026-03-04T00:00:00Z', code: 'internal', count: 1 }, { at: '2026-03-10T00:00:00+00:00', code: 'job_timeout', count: 3 }, { at: '2026-03-09T00:00:00Z', code: 'internal', count: 1 },
    ] }))
    expect([starts[0], starts.at(-1)]).toEqual(['2026-03-04T00:00:00.000Z', '2026-03-10T00:00:00.000Z'])
    expect(rows.map((r) => [r.code, r.total, r.counts])).toEqual([['job_timeout', 3, [0, 0, 0, 0, 0, 0, 3]], ['internal', 2, [1, 0, 0, 0, 0, 1, 0]]])
    expect(most).toBe(3)
  })
  it('counts by the hour for one day', () => {
    const { starts, rows } = failureRows(view({ days: 1, step: 'hour', failures: [{ at: '2026-03-10T12:00:00Z', code: 'internal', count: 2 }] }))
    expect(starts).toHaveLength(24)
    expect(rows[0]!.counts.at(-1)).toBe(2)
  })
})
