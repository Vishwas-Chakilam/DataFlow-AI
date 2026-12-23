import { BaseEdge, Background, Controls, getBezierPath, Handle, Position, ReactFlow, type Connection, type Edge, type EdgeProps, type Node, type NodeProps, type ReactFlowInstance } from '@xyflow/react'
import '@xyflow/react/base.css'
import { useEffect, useMemo, useRef, useState } from 'react'
import type { Diagnostic, Graph, GraphEdge, Registry } from '../../api/types'
import { NODE_HEIGHT, NODE_WIDTH } from '../../components/graph'
import { Icon, stageIcon } from '../../components/Icon'
import { isProblem, stageTitle } from './check'
import { edgeKey, specOf, whyNot, type Edit } from './editor'

type StageNode = Node<{ kind: string; title: string; inputs: string[]; outputs: string[]; problems: number }, 'stage'>
type FlowEdge = Edge<{ evidence: boolean }, 'flow'>

const READABLE = 0.7
const EDGE = 26

const spread = (index: number, total: number) => ({ left: `${(100 * (index + 1)) / (total + 1)}%` })

function StageBox({ data, selected }: NodeProps<StageNode>) {
  return (
    <div className={`wf-node${selected ? ' selected' : ''}${data.problems ? ' problem' : ''}`}>
      {data.inputs.map((port, i) => <Handle key={port} id={port} type="target" position={Position.Top} style={spread(i, data.inputs.length)} title={`Needs: ${port}`} />)}
      <span className="tile"><Icon name={stageIcon(data.kind)} /></span>
      <span className="wf-node-title">{data.title}</span>
      {data.problems > 0 && <span className="tone-attention" title="Has a problem"><Icon name="alert" size={16} /></span>}
      {data.outputs.map((port, i) => <Handle key={port} id={port} type="source" position={Position.Bottom} style={spread(i, data.outputs.length)} title={`Gives: ${port}`} />)}
    </div>
  )
}

/** A straight line past other stages would run behind them. Long ones keep to their own side and turn in at the end. */
function FlowPath({ sourceX: x, sourceY: y, targetX, targetY, sourcePosition, targetPosition, selected, data, id }: EdgeProps<FlowEdge>) {
  const [curve] = getBezierPath({ sourceX: x, sourceY: y, targetX, targetY, sourcePosition, targetPosition })
  const swing = x + NODE_WIDTH * 0.86
  const path = targetY - y < NODE_HEIGHT * 1.8 ? curve
    : Math.abs(x - targetX) < NODE_WIDTH / 2 ? `M${x},${y} C${swing},${y + 50} ${swing},${targetY - 50} ${targetX},${targetY}`
      : `M${x},${y} V${targetY - 70} C${x},${targetY - 14} ${targetX},${targetY - 52} ${targetX},${targetY}`
  return <BaseEdge id={id} path={path} interactionWidth={18} className={`wf-edge${data?.evidence ? ' evidence' : ''}${selected ? ' selected' : ''}`} />
}

const NODE_TYPES = { stage: StageBox }
const EDGE_TYPES = { flow: FlowPath }

export function Canvas({ graph, registry, diagnostics, selected, onSelect, editable, edit, onRefused }: {
  graph: Graph; registry: Registry; diagnostics: Diagnostic[]; selected: string | null; onSelect: (id: string | null) => void; editable: boolean
  edit: (edit: Edit) => void; onRefused: (reason: string | null) => void
}) {
  const wanted = useMemo(() => graph.nodes.map((n): StageNode => {
    const spec = specOf(registry, n.kind)
    const title = stageTitle(graph, registry, n.id)
    const [inputs, outputs] = [Object.keys(spec?.inputs ?? {}), Object.keys(spec?.outputs ?? {})]
    const problems = diagnostics.filter((d) => d.node_id === n.id && isProblem(d)).length
    return {
      id: n.id, type: 'stage', position: { x: n.position?.x ?? 0, y: n.position?.y ?? 0 }, width: NODE_WIDTH, height: NODE_HEIGHT, selected: n.id === selected,
      data: { kind: n.kind, title, inputs, outputs, problems },
      ariaLabel: `${title}. ${inputs.length ? `Needs ${inputs.join(', ')}. ` : ''}Gives ${outputs.join(', ')}.${problems ? ` ${problems} problems.` : ''}`,
    }
  }), [graph, registry, diagnostics, selected])

  // Positions follow the pointer here while a stage is dragged; the workflow changes once, when it is dropped.
  const [nodes, setNodes] = useState(wanted)
  // Sizes measured on screen carry over; without them a stage could not be dragged until it is measured again.
  useEffect(() => setNodes((now) => wanted.map((n) => ({ ...n, measured: now.find((m) => m.id === n.id)?.measured }))), [wanted])
  const [picked, setPicked] = useState<string | null>(null)
  const edges = useMemo(() => (graph.edges ?? []).map((e): FlowEdge => ({
    id: edgeKey(e), type: 'flow', source: e.source, sourceHandle: e.source_port, target: e.target, targetHandle: e.target_port, selected: edgeKey(e) === picked,
    data: { evidence: e.target_port === 'evidence' }, ariaLabel: `From ${stageTitle(graph, registry, e.source)} to ${stageTitle(graph, registry, e.target)}`,
  })), [graph, registry, picked])
  const pickedEdge = (graph.edges ?? []).find((e) => edgeKey(e) === picked)

  // Start with the full width in view. A tall workflow starts at its top rather than shrink until names cannot be read.
  const frame = useRef<HTMLDivElement>(null)
  const show = (flow: ReactFlowInstance<StageNode, FlowEdge>) => {
    const [area, size] = [flow.getNodesBounds(wanted), frame.current]
    if (!size || !area.width) return
    const [width, height] = [size.clientWidth, size.clientHeight]
    const zoom = Math.min(1, (width - 2 * EDGE) / area.width, Math.max(READABLE, (height - 2 * EDGE) / area.height))
    void flow.setViewport({ zoom, x: (width - area.width * zoom) / 2 - area.x * zoom, y: Math.max(EDGE, (height - area.height * zoom) / 2) - area.y * zoom })
  }

  const toEdge = (c: Connection | FlowEdge): GraphEdge => ({ source: c.source, source_port: c.sourceHandle ?? '', target: c.target, target_port: c.targetHandle ?? '' })

  return (
    <div className="wf-canvas" ref={frame}>
      <ReactFlow<StageNode, FlowEdge>
        nodes={nodes} edges={edges} nodeTypes={NODE_TYPES} edgeTypes={EDGE_TYPES}
        onNodesChange={(changes) => {
          setNodes((now) => changes.applyTo(now))
          for (const node of nodes) {
            for (const c of changes.getForNode(node.id)) {
              if (c.type === 'select' && c.selected) { onSelect(node.id); setPicked(null) }
              if (c.type === 'position' && !c.dragging && c.position && editable) edit({ type: 'move', positions: { [node.id]: { x: Math.round(c.position.x), y: Math.round(c.position.y) } } })
            }
          }
        }}
        onEdgesChange={(changes) => {
          for (const e of edges) for (const c of changes.getForEdge(e.id)) if (c.type === 'select') setPicked((now) => (c.selected ? e.id : now === e.id ? null : now))
        }}
        onPaneClick={() => { onSelect(null); setPicked(null); onRefused(null) }}
        onConnect={(c) => { edit({ type: 'connect', edge: toEdge(c) }); onRefused(null) }}
        isValidConnection={(c) => whyNot(graph, registry, toEdge(c)) === null}
        onConnectEnd={(_, state) => {
          const { fromHandle, toHandle } = state
          if (state.isValid || !fromHandle || !toHandle || fromHandle.nodeId === toHandle.nodeId) return
          const [from, to] = fromHandle.type === 'source' ? [fromHandle, toHandle] : [toHandle, fromHandle]
          onRefused(from.type === to.type ? 'Connect the bottom of one stage to the top of another.'
            : whyNot(graph, registry, { source: from.nodeId, source_port: from.id ?? '', target: to.nodeId, target_port: to.id ?? '' }))
        }}
        onBeforeDelete={async ({ nodes: gone, edges: cut }) => {
          const [node, edge] = [gone[0], cut[0]]
          if (node) { edit({ type: 'remove', id: node.id }); onSelect(null) } else if (edge) edit({ type: 'disconnect', edge: toEdge(edge) })
          return false // the workflow is the source of truth; the canvas redraws from it
        }}
        nodesDraggable={editable} nodesConnectable={editable} deleteKeyCode={editable ? ['Delete', 'Backspace'] : null}
        selectionKeyCode={null} multiSelectionKeyCode={null} zoomOnScroll={false} panOnScroll minZoom={0.3} maxZoom={1.4}
        onInit={show} fitViewOptions={{ padding: '28px', maxZoom: 1 }} elevateEdgesOnSelect={false} elevateNodesOnSelect={false} forceColorMode="light" connectionRadius={34}
      >
        <Background gap={22} size={1.4} color="#e4e4e7" />
        <Controls showInteractive={false} position="bottom-left" />
      </ReactFlow>
      {pickedEdge && editable && (
        <div className="wf-edge-bar">
          <span>{stageTitle(graph, registry, pickedEdge.source)} to {stageTitle(graph, registry, pickedEdge.target)}</span>
          <button type="button" className="btn small" onClick={() => { edit({ type: 'disconnect', edge: pickedEdge }); setPicked(null) }}>Disconnect</button>
        </div>
      )}
    </div>
  )
}
