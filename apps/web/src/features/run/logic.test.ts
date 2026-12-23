import { describe, expect, it } from 'vitest'
import type { Graph, MissingnessView, NodeView, Run, RunEvent, RunMemory } from '../../api/types'
import { dependents, focusStage, guidanceWords, logLine, memoryWords, pendingCommand, reviewWords, wasDeleted } from './logic'

const node = (node_id: string, state: string, more = {}) => ({ node_id, kind: node_id, state, receipt: null, reason: null, finished_at: null, ...more }) as unknown as NodeView
const receipt = (rows: object) => ({ receipt: { rows } })
const edge = (source: string, target: string) => ({ source, source_port: 'out', target, target_port: 'in' })
const graph = {
  nodes: ['inspect', 'deduplicate', 'missing', 'model', 'publish'].map((id) => ({ id, kind: id, params: {} })),
  edges: [edge('inspect', 'deduplicate'), edge('deduplicate', 'missing'), edge('missing', 'model'), edge('model', 'publish'), edge('inspect', 'publish')],
} as unknown as Graph

describe('which stage to show', () => {
  it('puts a waiting decision before running work, and a failure before finished work', () => {
    expect(focusStage([node('a', 'completed'), node('b', 'active'), node('c', 'waiting')])).toBe('c')
    expect(focusStage([node('a', 'completed'), node('b', 'failed'), node('c', 'skipped')])).toBe('b')
  })
  it('shows the stage that finished last once everything is done', () => {
    expect(focusStage([node('a', 'completed', { finished_at: '2026-01-01T00:00:02Z' }), node('b', 'completed', { finished_at: '2026-01-01T00:00:01Z' })])).toBe('a')
    expect(focusStage([])).toBeNull()
  })
})

describe('memories in a plan', () => {
  it('tells looked at from used', () => {
    const memory = (id: string, used: boolean) => ({ id, used }) as RunMemory
    const both = memoryWords([memory('a', true), memory('b', false), memory('c', false)])
    expect(both.title).toBe('Luna looked at 3 memories from earlier runs and used 1')
    expect(both.groups.map((g) => [g.title, g.items.length])).toEqual([['Used', 1], ['Looked at only', 2]])
    expect(memoryWords([memory('b', false)])).toMatchObject({ title: 'Luna looked at 1 memory from earlier runs and used none', groups: [{ title: 'Looked at only' }] })
  })
})

describe('own skills and plugins in a plan', () => {
  it('says what became of each', () => {
    expect(guidanceWords(undefined)).toEqual([])
    const said = (status: string) => guidanceWords({ skills: [{ name: 'a', version: 1, status }], presets: [] })[0]!.what
    expect(said('not_used')).toMatch(/not sent/)
    for (const status of ['sent', 'listed', 'maybe_sent']) expect(said(status)).toMatch(/sent to the outside model.*built-in rules made this plan/i)
    expect(guidanceWords({ skills: [{ name: 'monthly', version: 2, status: 'not_used' }], presets: [{ plugin: 'strict', stage: 'missing', option: 'max_missing_fraction', status: 'limited' }] })).toEqual([
      { name: 'Skill monthly, version 2', what: 'Not used and not sent: the built-in rules cannot read skills' },
      { name: 'Plugin strict: missing, max missing fraction', what: 'Set as far as your organization’s rules allow' },
    ])
  })
})

describe('what a review says', () => {
  it('names the stages a refusal skips, but not the summary, which runs either way', () => {
    expect(dependents(graph, 'deduplicate')).toEqual(['missing', 'model'])
  })
  it('puts the number of rows left out on the approve button', () => {
    const words = reviewWords(node('deduplicate', 'waiting', receipt({ input: 1010, output: 1000, merged: 4, quarantined: 6, rejected: 0 })), ['Model'])
    expect(words.approve).toBe('Continue with 6 rows left out')
    expect(words.approveEffect).toContain('1,000 rows go on')
    expect(words.rejectEffect).toContain('Model will be skipped')
  })
  it('says that no rows are left out when gaps are accepted, and names the field', () => {
    const column = { column: 'amount', is_model_field: true, exceeds_policy: true, absent: 30, unknown: 10, invalid: 0, ambiguous: 0, denominator: 100 }
    const gaps = { policy_limit: 0.2, columns: [column, { ...column, column: 'note', is_model_field: false }] } as unknown as MissingnessView
    const words = reviewWords(node('missing', 'waiting', receipt({ input: 100, output: 100 })), [], gaps)
    expect(words.question).toMatch(/^amount \(40(\.0)?%\) has more missing values than your organization’s limit of 20(\.0)?%/)
    expect(words.approveEffect).toContain('No rows are left out')
  })
})

describe('the state of a run', () => {
  const run = (more: object) => ({ status: 'running', nodes: [], commands: [], ...more }) as unknown as Run
  it('shows a command only until the run acts on it', () => {
    expect(pendingCommand(run({ commands: [{ action: 'pause', status: 'accepted' }] }))).toEqual({ action: 'pause', word: 'Pausing' })
    expect(pendingCommand(run({ commands: [{ action: 'pause', status: 'applied' }] }))).toBeNull()
    expect(pendingCommand(run({ status: 'cancelled', commands: [{ action: 'cancel', status: 'accepted' }] }))).toBeNull()
  })
  it('tells deleted evidence from a run that never got that far', () => {
    expect(wasDeleted(run({ status: 'completed', nodes: [node('a', 'completed')] }))).toBe(true)
    expect(wasDeleted(run({ status: 'cancelled', nodes: [node('a', 'cancelled')] }))).toBe(false)
    expect(wasDeleted(run({ nodes: [node('a', 'completed')] }))).toBe(false)
  })
})

describe('the activity log', () => {
  const line = (type: string, data: object) => logLine({ seq: 1, type, data, created_at: '2026-01-01T00:00:00Z' } as RunEvent, (id) => id)?.text
  it('writes events as sentences and leaves progress out', () => {
    expect(line('node.state', { node_id: 'Clean', state: 'active', attempt: 2 })).toBe('Clean: started again, attempt 2')
    expect(line('node.state', { node_id: 'Clean', state: 'queued', review: 'rejected' })).toBe('Clean: a reviewer chose not to continue')
    expect(line('plan.created', { source: 'replan', changed: false })).toBe('Luna checked the plan after cleaning and kept it')
    expect(line('node.progress', { node_id: 'Clean', fraction: 0.5 })).toBeUndefined()
    expect(line('run.status', { status: 'unheard_of' })).toBeUndefined()
  })
})
