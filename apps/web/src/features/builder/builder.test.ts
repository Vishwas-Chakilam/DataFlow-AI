import { describe, expect, it } from 'vitest'
import type { Graph, NodeSpec, Registry } from '../../api/types'
import { editorReducer, portsMatch, sourcesFor, startEditor, whyNot, type Edit } from './editor'
import { paramFields, paramText, readNumber, showNumber } from './schema'

const spec = (kind: string, inputs: Record<string, string>, outputs: Record<string, string>, properties: Record<string, unknown> = {}): NodeSpec => ({
  kind, title: kind, purpose: '', inputs, outputs, multi_inputs: kind === 'publish' ? ['evidence'] : [], cost_units: 1, memory_mb: 1, timeout_seconds: 1, recipe_version: '1', params_schema: { properties },
})
const registry: Registry = {
  version: 'registry/1', rules: {},
  nodes: [spec('inspect', {}, { table: 'table' }), spec('standardize', { table: 'table' }, { table: 'table' }), spec('train', { table: 'table' }, { model: 'model' }), spec('publish', { evidence: 'evidence' }, { report: 'report' })],
}
const graph: Graph = {
  registry_version: 'registry/1',
  nodes: [{ id: 'inspect', kind: 'inspect' }, { id: 'standardize', kind: 'standardize' }, { id: 'train', kind: 'train' }, { id: 'publish', kind: 'publish' }],
  edges: [{ source: 'inspect', source_port: 'table', target: 'standardize', target_port: 'table' }],
}
const edge = (source: string, source_port: string, target: string, target_port: string) => ({ source, source_port, target, target_port })

describe('connecting stages', () => {
  it('matches ports by type, and lets evidence collect anything', () => {
    expect(portsMatch('table', 'table')).toBe(true)
    expect(portsMatch('model', 'table')).toBe(false)
    expect(portsMatch('model', 'evidence')).toBe(true)
    expect(portsMatch(undefined, 'evidence')).toBe(false)
  })
  it('explains every refusal', () => {
    expect(whyNot(graph, registry, edge('standardize', 'table', 'train', 'table'))).toBeNull()
    expect(whyNot(graph, registry, edge('train', 'model', 'standardize', 'table'))).toMatch(/needs a table input/)
    expect(whyNot(graph, registry, edge('inspect', 'table', 'standardize', 'table'))).toMatch(/already/)
    expect(whyNot(graph, registry, edge('standardize', 'table', 'standardize', 'table'))).toMatch(/itself/)
    const wired = { ...graph, edges: [edge('standardize', 'table', 'train', 'table')], nodes: [...graph.nodes, { id: 'standardize_2', kind: 'standardize' }] }
    expect(whyNot(wired, registry, edge('inspect', 'table', 'train', 'table'))).toMatch(/one table input/)
    const chain = { ...wired, edges: [edge('standardize', 'table', 'standardize_2', 'table')] }
    expect(whyNot(chain, registry, edge('standardize_2', 'table', 'standardize', 'table'))).toMatch(/loop/)
  })
  it('lists possible sources for an input', () => {
    expect(sourcesFor(graph, registry, 'publish', 'evidence').map((e) => e.source)).toEqual(['inspect', 'standardize', 'train'])
  })
})

describe('editing', () => {
  const apply = (...edits: Edit[]) => edits.reduce(editorReducer, startEditor(graph))
  it('adds a connected stage with its own ID', () => {
    const { graph: next } = apply({ type: 'add', spec: registry.nodes[1]!, after: 'standardize', registry })
    expect(next.nodes.at(-1)).toMatchObject({ id: 'standardize_2', kind: 'standardize' })
    expect(next.edges?.at(-1)).toEqual(edge('standardize', 'table', 'standardize_2', 'table'))
  })
  it('removes a stage together with its connections, and undoes both', () => {
    const removed = apply({ type: 'remove', id: 'standardize' })
    expect(removed.graph.edges).toEqual([])
    const back = editorReducer(removed, { type: 'undo' })
    expect(back.graph).toBe(graph)
    expect(editorReducer(back, { type: 'redo' }).graph).toBe(removed.graph)
  })
  it('drops redo after a new edit and ignores undo with no history', () => {
    const state = apply({ type: 'param', id: 'train', name: 'folds', value: 3 }, { type: 'undo' }, { type: 'param', id: 'train', name: 'folds', value: 4 })
    expect(state.future).toEqual([])
    expect(state.graph.nodes[2]?.params).toEqual({ folds: 4 })
    expect(apply({ type: 'undo' }).graph).toBe(graph)
  })
  it('undoes a series of moves of one stage together', () => {
    const at = (x: number): Edit => ({ type: 'move', positions: { train: { x, y: 0 } } })
    expect(apply(at(5), at(10), at(15)).past).toHaveLength(1)
    expect(apply(at(5), { type: 'undo' }).graph).toBe(graph)
  })
  it('clears a setting back to its default', () => {
    expect(apply({ type: 'param', id: 'train', name: 'folds', value: 3 }, { type: 'param', id: 'train', name: 'folds', value: undefined }).graph.nodes[2]?.params).toEqual({})
  })
})

describe('settings from a schema', () => {
  const fields = Object.fromEntries(paramFields(spec('x', {}, {}, {
    key: { anyOf: [{ type: 'string' }, { type: 'null' }], default: null, title: 'Event ID column', 'x-luna-column': true },
    date_order: { type: 'object', additionalProperties: { enum: ['day_first', 'month_first'], type: 'string' }, 'x-luna-column-map': true },
    candidates: { type: 'array', items: { enum: ['linear', 'forest'], type: 'string' } },
    delimiter: { enum: ['auto', '\t'], default: 'auto', type: 'string' },
    trim_text: { type: 'boolean', default: true },
    max_missing_fraction: { type: 'number', minimum: 0, maximum: 0.5, default: 0.4 },
    tolerance: { type: 'number', exclusiveMinimum: 0, maximum: 0.01 },
    folds: { type: 'integer', minimum: 3, maximum: 10, title: 'Folds' },
  })).map((f) => [f.name, f]))

  it('maps each kind of value to a control', () => {
    expect(Object.values(fields).map((f) => f.kind)).toEqual(['column', 'column_map', 'choices', 'choice', 'boolean', 'number', 'number', 'integer'])
    expect(fields.key).toMatchObject({ nullable: true, label: 'Event ID column', initial: null })
    expect(fields.candidates).toMatchObject({ options: ['linear', 'forest'], initial: undefined })
    expect(fields.date_order?.options).toEqual(['day_first', 'month_first'])
  })
  it('reads shares as percentages and respects limits', () => {
    const share = fields.max_missing_fraction!
    expect(showNumber(share, 0.07)).toBe('7')
    expect(readNumber(share, '7')).toEqual({ value: 0.07 })
    expect(readNumber(share, '51').error).toBe('Use a number from 0% to 50%.')
    expect(readNumber(share, '')).toEqual({})
    expect(readNumber(fields.tolerance!, '0').error).toMatch(/above 0/)
    expect(readNumber(fields.folds!, '3.5').error).toMatch(/whole/)
    expect(readNumber(fields.folds!, 'x').error).toMatch(/number/)
  })
  it('puts settings into words', () => {
    expect(paramText(fields.delimiter!, '\t')).toBe('Tab')
    expect(paramText(fields.max_missing_fraction!, 0.4)).toBe('40%')
    expect(paramText(fields.key!, null)).toBe('From the run setup')
    expect(paramText(fields.date_order!, { due: 'day_first' })).toBe('due: Day first (31/12)')
  })
})
