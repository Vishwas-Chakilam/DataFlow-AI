import type { Graph, GraphEdge } from '../api/types'

/** Stage size on the canvas, in pixels. */
export const NODE_WIDTH = 196
export const NODE_HEIGHT = 62
const COLUMN = 236
const ROW = 118

type Shape = Pick<Graph, 'nodes' | 'edges'>

/** Side branches keep to their own column so the main path reads straight down. */
const LANE: Record<string, number> = { profile: -1, explore: 1, segment: 1 }

/** Longest path from a start, so every connection points down. Stages in a loop settle at the rank reached so far. */
export function ranks(ids: string[], edges: GraphEdge[]): Map<string, number> {
  const rank = new Map(ids.map((id) => [id, 0]))
  for (let pass = 0; pass < ids.length; pass += 1) {
    let moved = false
    for (const e of edges) {
      const [from, to] = [rank.get(e.source), rank.get(e.target)]
      if (from === undefined || to === undefined || e.source === e.target || to > from || from + 1 >= ids.length) continue
      rank.set(e.target, from + 1)
      moved = true
    }
    if (!moved) break
  }
  return rank
}

/** Stages in the order their data flows, main path first within a step. */
export function flowOrder(graph: Shape): string[] {
  const rank = ranks(graph.nodes.map((n) => n.id), graph.edges ?? [])
  return graph.nodes
    .map((n, i) => ({ id: n.id, rank: rank.get(n.id) ?? 0, side: LANE[n.kind] ? 1 : 0, i }))
    .sort((a, b) => a.rank - b.rank || a.side - b.side || a.i - b.i)
    .map((n) => n.id)
}

export function layout(graph: Shape): Map<string, { x: number; y: number }> {
  const rank = ranks(graph.nodes.map((n) => n.id), graph.edges ?? [])
  const kind = new Map(graph.nodes.map((n) => [n.id, n.kind]))
  const taken = new Set<string>()
  const placed = new Map<string, { x: number; y: number }>()
  for (const id of flowOrder(graph)) {
    const row = rank.get(id) ?? 0
    const wanted = LANE[kind.get(id) ?? ''] ?? 0
    let lane = wanted
    for (let step = 1; taken.has(`${row}:${lane}`); step += 1) lane = wanted + (step % 2 ? 1 : -1) * Math.ceil(step / 2)
    taken.add(`${row}:${lane}`)
    placed.set(id, { x: lane * COLUMN, y: row * ROW })
  }
  return placed
}

/** Whether data can flow from one stage to the other. */
export function hasPath(edges: GraphEdge[], from: string, to: string): boolean {
  const queue = [from]
  const seen = new Set(queue)
  for (const id of queue) {
    if (id === to) return true
    for (const e of edges) if (e.source === id && !seen.has(e.target)) { seen.add(e.target); queue.push(e.target) }
  }
  return false
}

/** Connections that add nothing to the picture: a longer path already joins the same two stages. */
export const impliedEdges = (edges: GraphEdge[]): Set<GraphEdge> =>
  new Set(edges.filter((e) => edges.some((other) => other.source === e.source && other.target !== e.target && hasPath(edges, other.target, e.target))))

export interface PlanChange { id: string; kind: string; change: 'added' | 'removed' | 'settings'; settings?: { name: string; before: unknown; after: unknown }[] }

/** What a plan revision did to the plan before it. */
export function planChanges(before: Graph, after: Graph): PlanChange[] {
  const old = new Map(before.nodes.map((n) => [n.id, n]))
  const now = new Set(after.nodes.map((n) => n.id))
  const changes: PlanChange[] = []
  for (const node of after.nodes) {
    const previous = old.get(node.id)
    if (!previous) { changes.push({ id: node.id, kind: node.kind, change: 'added' }); continue }
    const [a, b] = [previous.params ?? {}, node.params ?? {}]
    // A plan may spell out defaults its predecessor left unset; that is not a change of settings.
    const settings = Object.keys(b)
      .filter((k) => k in a && JSON.stringify(a[k]) !== JSON.stringify(b[k]))
      .map((name) => ({ name, before: a[name], after: b[name] }))
    if (settings.length) changes.push({ id: node.id, kind: node.kind, change: 'settings', settings })
  }
  for (const node of before.nodes) if (!now.has(node.id)) changes.push({ id: node.id, kind: node.kind, change: 'removed' })
  return changes
}
