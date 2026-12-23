import { describe, expect, it } from 'vitest'
import type { Graph, GraphEdge } from '../api/types'
import { flowOrder, hasPath, impliedEdges, layout, planChanges, ranks } from './graph'

const edge = (source: string, target: string): GraphEdge => ({ source, source_port: 'table', target, target_port: 'table' })
const edges = [edge('inspect', 'profile'), edge('inspect', 'standardize'), edge('standardize', 'missing'), edge('standardize', 'explore'),
  edge('missing', 'publish'), edge('explore', 'publish'), edge('standardize', 'publish'), edge('profile', 'publish')]
const nodes = ['publish', 'inspect', 'profile', 'standardize', 'explore', 'missing'].map((id) => ({ id, kind: id }))

describe('graph', () => {
  it('orders stages by the flow of data, not by how they were saved', () => {
    expect(flowOrder({ nodes, edges })).toEqual(['inspect', 'standardize', 'profile', 'missing', 'explore', 'publish'])
  })

  it('gives every stage its own place and points connections down', () => {
    const places = layout({ nodes, edges })
    expect(new Set([...places.values()].map((p) => `${p.x},${p.y}`)).size).toBe(nodes.length)
    for (const e of edges) expect(places.get(e.target)!.y).toBeGreaterThan(places.get(e.source)!.y)
  })

  it('survives a loop', () => {
    const loop = [edge('a', 'b'), edge('b', 'a')]
    expect(ranks(['a', 'b'], loop).size).toBe(2)
    expect(hasPath(loop, 'a', 'b')).toBe(true)
  })

  it('finds the connections a longer path already implies', () => {
    expect([...impliedEdges(edges)].map((e) => `${e.source}>${e.target}`)).toEqual(['standardize>publish'])
  })

  it('reports added, removed and changed stages, but not defaults that were filled in', () => {
    const before: Graph = { registry_version: '1', nodes: [{ id: 'a', kind: 'inspect', params: {} }, { id: 'b', kind: 'train', params: { folds: 5 } }, { id: 'c', kind: 'export' }] }
    const after: Graph = { registry_version: '1', nodes: [{ id: 'a', kind: 'inspect', params: { delimiter: 'auto' } }, { id: 'b', kind: 'train', params: { folds: 3 } }, { id: 'd', kind: 'explore' }] }
    expect(planChanges(before, after)).toEqual([
      { id: 'b', kind: 'train', change: 'settings', settings: [{ name: 'folds', before: 5, after: 3 }] },
      { id: 'd', kind: 'explore', change: 'added' },
      { id: 'c', kind: 'export', change: 'removed' },
    ])
  })
})
