import { describe, expect, it } from 'vitest'
import type { NodeView, TimelineView } from '../../api/types'
import { buildTimeline, scale, story, summary } from './timeline'

const T0 = Date.parse('2026-03-01T10:00:00Z')
const iso = (s: number) => new Date(T0 + s * 1000).toISOString()
const attempt = (step: string, n: number, from: number, to: number | null, outcome: string, more = {}) =>
  ({ id: `${step}${n}`, source: 'stage', step, attempt: n, worker: 'w1', outcome, error_code: null, queue_seconds: 0, started_at: iso(from), finished_at: to === null ? null : iso(to), ...more })
const view = (attempts: object[], more = {}) =>
  ({ id: 'r', status: 'completed', created_at: iso(0), started_at: iso(1), finished_at: iso(60), server_time: iso(90), attempts, reviews: [], pauses: [], workflow_url: null, ...more }) as unknown as TimelineView
const build = (v: TimelineView, nodes: NodeView[] = [], leftOut: string[] = []) => buildTimeline(v, nodes, (id) => id.toUpperCase(), () => leftOut)

describe('the run timeline', () => {
  it('separates waiting for a worker, waiting to retry and working', () => {
    const t = build(view([
      attempt('clean', 1, 5, 10, 'failed', { queue_seconds: 2, error_code: 'storage_unavailable' }),
      attempt('clean', 2, 15, 25, 'committed', { queue_seconds: 1 }),
    ]))
    expect(t.rows.map((r) => r.title)).toEqual(['Starting', 'CLEAN'])
    expect(t.rows[1]!.spans.map((s) => [s.kind, s.from, s.to])).toEqual([['waiting', 3, 5], ['failed', 5, 10], ['waiting', 10, 14], ['waiting', 14, 15], ['working', 15, 25]])
    expect(t.rows[1]).toMatchObject({ waited: 7, worked: 15, attempts: 2 })
    expect(t.rows[1]!.story).toBe('Storage could not be reached. It was tried again after 5 s. That worked.')
    expect(summary(t)).toContain('1 step had to be tried more than once.')
  })
  it('measures unfinished work by the server’s clock, and a finished run by its end', () => {
    const live = build(view([attempt('a', 1, 10, null, 'started')], { finished_at: null, status: 'running' }))
    expect(live.end).toBe(90)
    expect(live.rows[1]!.spans.at(-1)).toMatchObject({ kind: 'working', to: 90 })
    expect(build(view([])).end).toBe(60)
  })
  it('shows time spent waiting for people on its own', () => {
    const t = build(view([attempt('a', 1, 0, 10, 'committed')], { reviews: [{ node_id: 'a', status: 'approved', opened_at: iso(10), decided_at: iso(30) }], pauses: [{ paused_at: iso(40), resumed_at: iso(50) }] }))
    expect(t.rows.map((r) => [r.title, r.person])).toEqual([['A', 20], ['Paused by a person', 10]])
  })
})

describe('what happened next', () => {
  const say = (attempts: object[], more = {}) => story(attempts as never, { live: false, leftOut: [], ...more })
  it('says nothing when nothing went wrong', () => expect(say([attempt('a', 1, 0, 1, 'committed')])).toBeNull())
  it('says when another worker took over', () => {
    expect(say([attempt('a', 1, 0, 5, 'lost'), attempt('a', 2, 45, 50, 'committed', { worker: 'w2' })])).toBe('The worker doing it stopped responding. Another worker took over after 40 s. That worked.')
  })
  it('says when a result was already saved', () => expect(say([attempt('a', 1, 0, 1, 'lost'), attempt('a', 2, 1, 1, 'recovered')])).toContain('nothing was done twice'))
  it('gives the reason when a step finished but stopped the run', () => {
    expect(say([attempt('a', 1, 0, 1, 'committed')], { node: { state: 'failed', reason: 'Too few rows are left.' }, leftOut: ['Model'] })).toBe('Too few rows are left. Model was left out because of it.')
  })
  it('names what a final failure cost, and does not promise a retry that is not coming', () => {
    const failed = [attempt('a', 1, 0, 1, 'failed', { error_code: 'resource_exhausted' })]
    expect(say(failed, { leftOut: ['Model', 'Export'] })).toBe('It ran out of memory. It was not tried again. Model, Export were left out because of it.')
    expect(say(failed, { live: true, node: { state: 'failed' } })).toContain('not tried again')
    expect(say(failed, { live: true, node: { state: 'active' } })).toBe('It ran out of memory. It will be tried again.')
  })
})

describe('the time axis', () => {
  it('is even when nothing waited for long', () => {
    const s = scale(build(view([attempt('a', 1, 0, 60, 'committed')])))
    expect(s.cuts).toEqual([])
    expect(s.at(30)).toBeCloseTo(0.5)
    expect(s.ticks.map((t) => t.label)).toEqual(['0', '10 s', '20 s', '30 s', '40 s', '50 s', '1 min'])
  })
  it('shortens a long wait for a person, so the work on both sides stays visible', () => {
    const day = 86400
    const t = build(view([attempt('a', 1, 0, 60, 'committed'), attempt('b', 1, day, day + 60, 'committed')], {
      finished_at: iso(day + 60), reviews: [{ node_id: 'a', status: 'approved', opened_at: iso(60), decided_at: iso(day) }],
    }))
    const s = scale(t)
    expect(s.cuts).toHaveLength(1)
    expect(s.at(60)).toBeGreaterThan(0.4)
    expect(s.at(day)).toBeCloseTo(1 - s.at(60))
    expect(s.at(day + 60)).toBe(1)
    expect(s.ticks.at(-1)!.label).toMatch(/^1 d/)
  })
  it('stands an empty run without dividing by nothing', () => expect(scale({ rows: [], end: 0 }).at(0)).toBe(0))
})
