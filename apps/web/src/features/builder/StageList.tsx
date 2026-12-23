import type { Diagnostic, Graph, Registry } from '../../api/types'
import { flowOrder } from '../../components/graph'
import { plural } from '../../components/format'
import { Icon, stageIcon } from '../../components/Icon'
import { isProblem, stageTitle } from './check'

/** The workflow as an ordered list: the same stages, connections and settings as the canvas, one row each. */
export function StageList({ graph, registry, diagnostics, selected, onSelect }: {
  graph: Graph; registry: Registry; diagnostics: Diagnostic[]; selected: string | null; onSelect: (id: string) => void
}) {
  return (
    <ol className="wf-list" aria-label="Stages in order">
      {flowOrder(graph).map((id, i) => {
        const node = graph.nodes.find((n) => n.id === id)
        const from = [...new Set((graph.edges ?? []).filter((e) => e.target === id).map((e) => stageTitle(graph, registry, e.source)))]
        const problems = diagnostics.filter((d) => d.node_id === id && isProblem(d)).length
        return (
          <li key={id}>
            <button type="button" aria-current={selected === id ? 'true' : undefined} onClick={() => onSelect(id)}>
              <span className="wf-index">{String(i + 1).padStart(2, '0')}</span>
              <span className="tile"><Icon name={stageIcon(node?.kind ?? '')} /></span>
              <span className="wf-name"><strong>{stageTitle(graph, registry, id)}</strong><span className="hint">{from.length ? `From ${from.join(', ')}` : 'Starts from the file'}</span></span>
              {problems > 0 && <span className="status tone-attention"><Icon name="alert" size={16} />{plural(problems, 'problem')}</span>}
              <Icon name="right" size={16} />
            </button>
          </li>
        )
      })}
    </ol>
  )
}
