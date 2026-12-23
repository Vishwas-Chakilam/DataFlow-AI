import { useState } from 'react'
import type { Graph, NodeSpec, Registry } from '../../api/types'
import { flowOrder } from '../../components/graph'
import { Icon, stageIcon } from '../../components/Icon'
import { Dialog, Field } from '../../components/ui'
import { stageTitle } from './check'
import { portsMatch, specOf } from './editor'

export function AddStageDialog({ graph, registry, after, onAdd, onClose }: {
  graph: Graph; registry: Registry; after: string | null; onAdd: (spec: NodeSpec, after?: string) => void; onClose: () => void
}) {
  const [source, setSource] = useState(after ?? '')
  const from = specOf(registry, graph.nodes.find((n) => n.id === source)?.kind ?? '')
  const fits = (spec: NodeSpec) => Boolean(from && Object.values(from.outputs).some((o) => Object.values(spec.inputs).some((i) => portsMatch(o, i))))
  return (
    <Dialog title="Add a stage" onClose={onClose}>
      <Field label="Feed it from" hint="You can connect or change this later.">
        {(p) => (
          <select {...p} value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="">Do not connect yet</option>
            {flowOrder(graph).map((id) => <option key={id} value={id}>{stageTitle(graph, registry, id)}</option>)}
          </select>
        )}
      </Field>
      <ul className="rows wf-kinds">
        {registry.nodes.map((spec) => {
          const connected = source !== '' && fits(spec)
          return (
            <li key={spec.kind}>
              <span className="tile"><Icon name={stageIcon(spec.kind)} /></span>
              <div className="grow">
                <p className="title">{spec.title}</p>
                <p className="sub">{spec.purpose}.{source && !connected && Object.keys(spec.inputs).length > 0 ? ` Cannot use the output of ${stageTitle(graph, registry, source)}.` : ''}</p>
              </div>
              <button type="button" className="btn small" aria-label={`Add ${spec.title}`} onClick={() => onAdd(spec, connected ? source : undefined)}>Add</button>
            </li>
          )
        })}
      </ul>
    </Dialog>
  )
}
