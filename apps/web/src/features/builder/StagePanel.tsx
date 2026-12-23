import { useId, useState } from 'react'
import type { Diagnostic, Graph, GraphNode, Registry } from '../../api/types'
import { Icon } from '../../components/Icon'
import { humanize } from '../../components/format'
import { Note } from '../../components/ui'
import { diagnosticText, isProblem, stageTitle } from './check'
import { edgeKey, portsMatch, sourcesFor, specOf, whyNot, type Edit } from './editor'
import { ParamInput } from './ParamInput'
import { paramFields } from './schema'

export function Diagnostics({ items }: { items: Diagnostic[] }) {
  return items.map((d, i) => (
    <Note key={i} tone={isProblem(d) ? 'attention' : 'neutral'} icon={isProblem(d) ? 'alert' : 'info'}>{diagnosticText(d)}</Note>
  ))
}

/** Everything about one stage that can be edited. The canvas and the list both use it, so neither can do more than the other. */
export function StagePanel({ graph, registry, node, diagnostics, columns, editable, edit, onSelect, onRemove }: {
  graph: Graph; registry: Registry; node: GraphNode; diagnostics: Diagnostic[]; columns: string[]; editable: boolean
  edit: (edit: Edit) => void; onSelect: (id: string) => void; onRemove: () => void
}) {
  const spec = specOf(registry, node.kind)
  if (!spec) return <Note tone="attention" icon="alert">This release does not have a “{node.kind}” stage. Remove it to continue.</Note>
  const fields = paramFields(spec)
  const fieldOf = (d: Diagnostic) => (isProblem(d) ? fields.find((f) => f.name === d.field?.split('.')[0])?.name : undefined)
  const general = diagnostics.filter((d) => !fieldOf(d))
  const outgoing = (graph.edges ?? []).filter((e) => e.source === node.id)
  // The last stage has an output of its own, but no other stage takes it.
  const feeds = registry.nodes.some((n) => n.kind !== spec.kind && Object.values(n.inputs).some((i) => Object.values(spec.outputs).some((o) => portsMatch(o, i))))
  return (
    <div className="wf-stage-panel">
      <p className="muted">{spec.purpose}.</p>
      <Diagnostics items={general} />
      {Object.keys(spec.inputs).length > 0 && (
        <section>
          <h3>Gets data from</h3>
          {Object.keys(spec.inputs).map((port) => <Input key={port} {...{ graph, registry, node, port, editable, edit, onSelect }} />)}
        </section>
      )}
      {feeds && <section>
        <h3>Sends data to</h3>
        {outgoing.length === 0 ? <p className="hint">Nothing yet. Open the stage that should use it and choose this one as its source.</p> : (
          <ul className="wf-links">
            {outgoing.map((e) => <li key={edgeKey(e)}><button type="button" className="link" onClick={() => onSelect(e.target)}>{stageTitle(graph, registry, e.target)}</button></li>)}
          </ul>
        )}
      </section>}
      {fields.length > 0 && (
        <section className="wf-settings">
          <h3>Settings</h3>
          {fields.map((f) => {
            const found = diagnostics.find((d) => fieldOf(d) === f.name)
            return (
              <ParamInput key={`${node.id}.${f.name}`} field={f} value={node.params?.[f.name]} columns={columns} disabled={!editable}
                error={found && diagnosticText(found)} onChange={(value) => edit({ type: 'param', id: node.id, name: f.name, value })} />
            )
          })}
        </section>
      )}
      {editable && <button type="button" className="btn small danger" onClick={onRemove}><Icon name="trash" size={15} />Remove stage</button>}
    </div>
  )
}

function Input({ graph, registry, node, port, editable, edit, onSelect }: {
  graph: Graph; registry: Registry; node: GraphNode; port: string; editable: boolean; edit: (edit: Edit) => void; onSelect: (id: string) => void
}) {
  const id = useId()
  const [why, setWhy] = useState(false)
  const spec = specOf(registry, node.kind)
  const current = (graph.edges ?? []).filter((e) => e.target === node.id && e.target_port === port)
  const open = editable && (current.length === 0 || Boolean(spec?.multi_inputs.includes(port)))
  const possible = open ? sourcesFor(graph, registry, node.id, port) : []
  const refused = graph.nodes.filter((n) => n.id !== node.id && !possible.some((e) => e.source === n.id) && !current.some((e) => e.source === n.id)).map((n) => {
    const source_port = Object.keys(specOf(registry, n.kind)?.outputs ?? {})[0] ?? ''
    return { id: n.id, reason: whyNot(graph, registry, { source: n.id, source_port, target: node.id, target_port: port }) }
  })
  return (
    <>
      {current.length > 0 && (
        <ul className="wf-links">
          {current.map((e) => (
            <li key={edgeKey(e)}>
              <button type="button" className="link" onClick={() => onSelect(e.source)}>{stageTitle(graph, registry, e.source)}</button>
              <span className="muted">{humanize(e.source_port).toLowerCase()}</span>
              {editable && <button type="button" className="btn icon-only quiet small" aria-label={`Disconnect ${stageTitle(graph, registry, e.source)}`} onClick={() => edit({ type: 'disconnect', edge: e })}><Icon name="close" size={14} /></button>}
            </li>
          ))}
        </ul>
      )}
      {open && (
        <>
          <label className="sr-only" htmlFor={id}>Add a source</label>
          <select id={id} value="" disabled={possible.length === 0} onChange={(e) => { const found = possible.find((p) => edgeKey(p) === e.target.value); if (found) edit({ type: 'connect', edge: found }) }}>
            <option value="">{possible.length ? 'Add a source' : 'No other stage can feed this one'}</option>
            {possible.map((e) => <option key={edgeKey(e)} value={edgeKey(e)}>{stageTitle(graph, registry, e.source)}</option>)}
          </select>
          {refused.length > 0 && <button type="button" className="link hint" aria-expanded={why} onClick={() => setWhy(!why)}>Why are some stages missing?</button>}
          {why && <ul className="wf-why">{refused.map((r) => <li key={r.id}><strong>{stageTitle(graph, registry, r.id)}.</strong> {r.reason}</li>)}</ul>}
        </>
      )}
    </>
  )
}
