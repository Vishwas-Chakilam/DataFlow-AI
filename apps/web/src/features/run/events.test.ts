import { describe, expect, it } from 'vitest'
import type { Run, RunEvent } from '../../api/types'
import { announcement, applyEvent, nextLink, staleReads, type Link } from './events'

const node = (node_id: string, state: 'queued' | 'active') => ({ node_id, kind: node_id, state, progress: 0, progress_code: null, attempts: 0, reason: null, receipt: null, started_at: null, finished_at: null })
const run = { status: 'running', last_seq: 4, nodes: [node('inspect', 'active'), node('deduplicate', 'queued')] } as unknown as Run
const event = (seq: number, type: string, data: Record<string, unknown>): RunEvent => ({ seq, type, data, created_at: '2026-01-01T00:00:00Z' })

describe('applying events', () => {
  it('moves progress and state without touching other stages', () => {
    const next = applyEvent(run, event(5, 'node.progress', { node_id: 'inspect', fraction: 0.4, code: 'reading_rows' }))
    expect(next.nodes[0]).toMatchObject({ progress: 0.4, progress_code: 'reading_rows' })
    expect(next.nodes[1]).toBe(run.nodes[1])
    const started = applyEvent(next, event(6, 'node.state', { node_id: 'deduplicate', state: 'active', attempt: 2 }))
    expect(started.nodes[1]).toMatchObject({ state: 'active', attempts: 2, started_at: '2026-01-01T00:00:00Z' })
    expect(started.last_seq).toBe(6)
  })
  it('ignores events that are already in the snapshot', () => {
    expect(applyEvent(run, event(4, 'run.status', { status: 'failed' }))).toBe(run)
  })
  it('ignores states it does not know', () => {
    expect(applyEvent(run, event(5, 'run.status', { status: 'exploded' })).status).toBe('running')
  })
})

describe('what an event makes stale', () => {
  it('refreshes the view a stage writes when the stage ends or waits', () => {
    for (const state of ['completed', 'waiting', 'failed']) {
      expect(staleReads(run, event(5, 'node.state', { node_id: 'deduplicate', state }))).toEqual(['snapshot', 'attempts', 'artifacts', 'cleaning'])
    }
    expect(staleReads(run, event(5, 'node.state', { node_id: 'deduplicate', state: 'active' }))).toEqual(['snapshot', 'attempts'])
  })
  it('asks for nothing on progress', () => {
    expect(staleReads(run, event(5, 'node.progress', { node_id: 'inspect', fraction: 1 }))).toEqual([])
  })
})

describe('announcements', () => {
  const title = (id: string) => id.toUpperCase()
  it('speaks when a stage ends, and stays quiet on progress', () => {
    expect(announcement(event(1, 'node.state', { node_id: 'a', state: 'completed' }), title)).toBe('A: done')
    expect(announcement(event(1, 'node.state', { node_id: 'a', state: 'active' }), title)).toBeNull()
    expect(announcement(event(1, 'node.progress', { node_id: 'a' }), title)).toBeNull()
    expect(announcement(event(1, 'plan.created', { changed: false }), title)).toBeNull()
  })
})

describe('connection', () => {
  const after = (...events: Parameters<typeof nextLink>[1][]) => events.reduce(nextLink, { connection: 'connecting', failures: 0 } as Link)
  it('reconnects, then falls back to polling, then recovers', () => {
    expect(after('open').connection).toBe('live')
    expect(after('open', 'error').connection).toBe('reconnecting')
    expect(after('open', 'error', 'error', 'error').connection).toBe('polling')
    expect(after('error', 'error', 'error', 'error').connection).toBe('polling')
    expect(after('error', 'error', 'error', 'open')).toEqual({ connection: 'live', failures: 0 })
  })
  it('stays ended or signed out', () => {
    expect(after('end', 'error').connection).toBe('ended')
    expect(after('signed_out', 'open').connection).toBe('signed_out')
  })
})
