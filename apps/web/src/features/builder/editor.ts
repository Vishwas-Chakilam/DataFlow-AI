import type { Graph, GraphEdge, GraphNode, NodeSpec, Registry } from '../../api/types'
import { hasPath, layout, NODE_HEIGHT, NODE_WIDTH } from '../../components/graph'

export interface Editor {
  graph: Graph
  past: Graph[]
  future: Graph[]
  /** The graph as last saved, to tell whether there is anything to save. */
  saved: Graph
  /** The stage moved by the last edit. Moving it again joins that step, so arrow keys do not fill the history. */
  moving: string | null
}

export type Edit =
  | { type: 'load'; graph: Graph }
  | { type: 'saved'; graph: Graph }
  | { type: 'add'; spec: NodeSpec; after?: string; registry: Registry }
  | { type: 'remove'; id: string }
  | { type: 'move'; positions: Record<string, { x: number; y: number }> }
  | { type: 'tidy' }
  | { type: 'connect'; edge: GraphEdge }
  | { type: 'disconnect'; edge: GraphEdge }
  | { type: 'param'; id: string; name: string; value: unknown }
  | { type: 'undo' }
  | { type: 'redo' }

const KEPT = 100
const STEP = NODE_HEIGHT * 1.9

export const sameEdge = (a: GraphEdge, b: GraphEdge) =>
  a.source === b.source && a.source_port === b.source_port && a.target === b.target && a.target_port === b.target_port
export const edgeKey = (e: GraphEdge) => `${e.source}.${e.source_port}>${e.target}.${e.target_port}`

export const specOf = (registry: Registry, kind: string) => registry.nodes.find((n) => n.kind === kind)

/** Evidence inputs collect anything; every other input needs its own type. */
export const portsMatch = (output: string | undefined, input: string | undefined) =>
  output !== undefined && input !== undefined && (input === 'evidence' || input === output)

/** Why two ports cannot be connected, in words, or null when they can. */
export function whyNot(graph: Graph, registry: Registry, edge: GraphEdge): string | null {
  const edges = graph.edges ?? []
  const [from, to] = [graph.nodes.find((n) => n.id === edge.source), graph.nodes.find((n) => n.id === edge.target)]
  const [source, target] = [from && specOf(registry, from.kind), to && specOf(registry, to.kind)]
  if (!source || !target) return 'One of these stages does not exist.'
  if (edge.source === edge.target) return 'A stage cannot feed itself.'
  const [output, input] = [source.outputs[edge.source_port], target.inputs[edge.target_port]]
  if (!portsMatch(output, input)) return `${source.title} gives a ${output ?? 'different'} output, but ${target.title} needs a ${input ?? 'different'} input.`
  if (edges.some((e) => sameEdge(e, edge))) return 'These stages are already connected.'
  if (!target.multi_inputs.includes(edge.target_port) && edges.some((e) => e.target === edge.target && e.target_port === edge.target_port)) {
    return `${target.title} accepts one ${input} input. Remove the current one first.`
  }
  if (hasPath(edges, edge.target, edge.source)) return 'That would make a loop. Data can only move forward.'
  return null
}

/** Every connection that could feed one input. */
export function sourcesFor(graph: Graph, registry: Registry, target: string, port: string): GraphEdge[] {
  return graph.nodes.flatMap((n) => Object.keys(specOf(registry, n.kind)?.outputs ?? {})
    .map((source_port) => ({ source: n.id, source_port, target, target_port: port }))
    .filter((edge) => whyNot(graph, registry, edge) === null))
}

function freshId(graph: Graph, kind: string): string {
  const taken = new Set(graph.nodes.map((n) => n.id))
  let id = kind
  for (let i = 2; taken.has(id); i += 1) id = `${kind}_${i}`
  return id
}

function add(graph: Graph, registry: Registry, spec: NodeSpec, after?: string): Graph {
  const id = freshId(graph, spec.kind)
  const before = graph.nodes.find((n) => n.id === after)?.position
  const lowest = Math.max(-NODE_HEIGHT, ...graph.nodes.map((n) => n.position?.y ?? 0))
  // Below its source, or beside whatever is already there.
  const position = before ? { x: before.x ?? 0, y: (before.y ?? 0) + STEP } : { x: 0, y: lowest + STEP }
  const covered = () => graph.nodes.some((n) => Math.abs((n.position?.x ?? 0) - position.x) < NODE_WIDTH && Math.abs((n.position?.y ?? 0) - position.y) < NODE_HEIGHT)
  while (covered()) position.x += NODE_WIDTH + 40
  let next: Graph = { ...graph, nodes: [...graph.nodes, { id, kind: spec.kind, params: {}, position }] }
  for (const port of after ? Object.keys(spec.inputs) : []) {
    const edge = sourcesFor(next, registry, id, port).find((e) => e.source === after)
    if (edge) next = { ...next, edges: [...(next.edges ?? []), edge] }
  }
  return next
}

export const without = <T,>(map: Record<string, T>, key: string): Record<string, T> => Object.fromEntries(Object.entries(map).filter(([k]) => k !== key))

const patchNode = (graph: Graph, id: string, patch: (node: GraphNode) => GraphNode): Graph =>
  ({ ...graph, nodes: graph.nodes.map((n) => (n.id === id ? patch(n) : n)) })

export const tidy = (graph: Graph): Graph => {
  const places = layout(graph)
  return { ...graph, nodes: graph.nodes.map((n) => ({ ...n, position: places.get(n.id) ?? { x: 0, y: 0 } })) }
}

function change(graph: Graph, edit: Edit): Graph {
  const edges = graph.edges ?? []
  switch (edit.type) {
    case 'add': return add(graph, edit.registry, edit.spec, edit.after)
    case 'remove': return { ...graph, nodes: graph.nodes.filter((n) => n.id !== edit.id), edges: edges.filter((e) => e.source !== edit.id && e.target !== edit.id) }
    case 'move': return { ...graph, nodes: graph.nodes.map((n) => (edit.positions[n.id] ? { ...n, position: edit.positions[n.id] } : n)) }
    case 'tidy': return tidy(graph)
    case 'connect': return edges.some((e) => sameEdge(e, edit.edge)) ? graph : { ...graph, edges: [...edges, edit.edge] }
    case 'disconnect': return { ...graph, edges: edges.filter((e) => !sameEdge(e, edit.edge)) }
    case 'param': return patchNode(graph, edit.id, (n) => {
      const rest = without(n.params ?? {}, edit.name)
      return { ...n, params: edit.value === undefined ? rest : { ...rest, [edit.name]: edit.value } }
    })
    default: return graph
  }
}

export const startEditor = (graph: Graph): Editor => ({ graph, saved: graph, past: [], future: [], moving: null })

export function editorReducer(state: Editor, edit: Edit): Editor {
  const { graph, past, future } = state
  switch (edit.type) {
    case 'load': return startEditor(edit.graph)
    case 'saved': return { ...state, saved: edit.graph }
    case 'undo': {
      const previous = past.at(-1)
      return previous ? { ...state, moving: null, graph: previous, past: past.slice(0, -1), future: [graph, ...future] } : state
    }
    case 'redo': {
      const [next, ...rest] = future
      return next ? { ...state, moving: null, graph: next, past: [...past, graph], future: rest } : state
    }
    default: {
      const next = change(graph, edit)
      if (next === graph) return state
      const moving = edit.type === 'move' ? Object.keys(edit.positions).join() : null
      const joins = moving !== null && moving === state.moving
      return { ...state, graph: next, past: joins ? past : [...past, graph].slice(-KEPT), future: [], moving }
    }
  }
}
