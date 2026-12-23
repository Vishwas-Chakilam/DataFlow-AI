import type { ReactNode } from 'react'
import type { Graph, NodeView } from '../../api/types'
import { count, duration, percent, secondsBetween } from '../../components/format'
import { flowOrder, impliedEdges, layout, NODE_HEIGHT, NODE_WIDTH } from '../../components/graph'
import { Icon, stageIcon } from '../../components/Icon'
import { Status } from '../../components/ui'
import { NODE_STATE, progressWord } from '../../components/words'

interface PlanProps { graph: Graph; nodes: NodeView[]; titleOf: (id: string) => string; selected: string | null; onSelect: (id: string) => void }

const SCALE = 0.84 // rows sit closer than in the editor: nothing here needs room to be dragged
const LANE_GAP = 36

/** One line on what a stage is doing or did. */
function outcome(node: NodeView | undefined): string {
  if (!node) return 'Queued'
  if (node.state === 'active') return `${progressWord(node.progress_code)}${node.progress > 0 ? `, ${percent(Math.min(node.progress, 1))}` : ''}`
  if (node.state === 'completed') {
    const rows = node.receipt?.rows
    return rows ? `${count(rows.output)} rows` : node.started_at && node.finished_at ? `Done in ${duration(secondsBetween(node.started_at, node.finished_at))}` : 'Done'
  }
  return NODE_STATE[node.state].word
}

function Meter({ node }: { node: NodeView }) {
  return <span className="run-meter" aria-hidden="true"><span style={{ width: `${100 * Math.min(1, Math.max(0.03, node.progress))}%` }} /></span>
}

/** The plan as it stands, drawn from the run's own graph. Each stage is a button, in the order data flows. */
export function PlanGraph({ graph, nodes, titleOf, selected, onSelect }: PlanProps) {
  const places = layout(graph)
  const state = new Map(nodes.map((n) => [n.node_id, n]))
  const [xs, ys] = [[...places.values()].map((p) => p.x), [...places.values()].map((p) => p.y * SCALE)]
  const left = Math.min(...xs)
  const [width, height] = [Math.max(...xs) - left + NODE_WIDTH, Math.max(...ys) + NODE_HEIGHT]
  const at = (id: string) => { const p = places.get(id) ?? { x: 0, y: 0 }; return { x: p.x - left, y: p.y * SCALE } }
  const implied = impliedEdges(graph.edges ?? [])
  return (
    <div className="run-graph" style={{ width, height }}>
      <svg width={width} height={height} aria-hidden="true">
        {(graph.edges ?? []).filter((e) => !implied.has(e)).map((e) => {
          const [a, b] = [at(e.source), at(e.target)]
          const [x1, y1, x2, y2] = [a.x + NODE_WIDTH / 2, a.y + NODE_HEIGHT, b.x + NODE_WIDTH / 2, b.y]
          const turn = y2 - LANE_GAP // change lanes only between two rows, so no line runs behind a stage
          const reached = state.get(e.source)?.state === 'completed'
          return <path key={`${e.source}.${e.source_port}.${e.target}`} className={reached ? 'reached' : undefined} d={x1 === x2 ? `M${x1},${y1} V${y2}` : `M${x1},${y1} V${turn} C${x1},${y2 - 4} ${x2},${turn + 4} ${x2},${y2}`} />
        })}
      </svg>
      {flowOrder(graph).map((id) => {
        const node = state.get(id)
        const kind = graph.nodes.find((n) => n.id === id)?.kind ?? ''
        const label = NODE_STATE[node?.state ?? 'queued']
        const place = at(id)
        return (
          <button key={id} type="button" className={`run-node is-${node?.state ?? 'queued'}`} aria-pressed={selected === id} onClick={() => onSelect(id)}
            style={{ left: place.x, top: place.y, width: NODE_WIDTH, height: NODE_HEIGHT }}>
            <span className="tile"><Icon name={stageIcon(kind)} /></span>
            <span className="run-node-text"><strong>{titleOf(id)}</strong><span className="hint">{outcome(node)}</span></span>
            <span className={`tone-${label.tone}`}><Icon name={label.icon} size={17} /><span className="sr-only">{label.word}</span></span>
            {node?.state === 'active' && <Meter node={node} />}
          </button>
        )
      })}
    </div>
  )
}

/** The same plan as an ordered list, with the chosen stage opened in place. */
export function PlanList({ graph, nodes, titleOf, selected, onSelect, children }: Omit<PlanProps, 'onSelect'> & { onSelect: (id: string | null) => void; children: ReactNode }) {
  const state = new Map(nodes.map((n) => [n.node_id, n]))
  return (
    <ol className="run-list" aria-label="Stages in order">
      {flowOrder(graph).map((id) => {
        const node = state.get(id)
        const open = selected === id
        const from = [...new Set((graph.edges ?? []).filter((e) => e.target === id).map((e) => titleOf(e.source)))]
        const kind = graph.nodes.find((n) => n.id === id)?.kind
        return (
          <li key={id}>
            <button type="button" aria-expanded={open} onClick={() => onSelect(open ? null : id)}>
              <span className="tile"><Icon name={stageIcon(kind ?? '')} /></span>
              <span className="run-node-text"><strong>{titleOf(id)}</strong>
                <span className="hint">{node?.state === 'active' || node?.receipt?.rows ? outcome(node) : !from.length ? 'Starts from the file' : kind === 'publish' ? 'Uses every stage' : `After ${from.join(', ')}`}</span>
              </span>
              <Status small label={NODE_STATE[node?.state ?? 'queued']} />
              <span className={open ? 'flip' : undefined}><Icon name="down" size={16} /></span>
            </button>
            {node?.state === 'active' && <Meter node={node} />}
            {open && <div className="run-list-detail">{children}</div>}
          </li>
        )
      })}
    </ol>
  )
}
