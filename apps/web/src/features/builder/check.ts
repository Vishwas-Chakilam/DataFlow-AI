import { useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api, call } from '../../api/client'
import type { DatasetVersion, Diagnostic, Graph, Registry, Validation } from '../../api/types'
import { duration } from '../../components/format'
import { specOf } from './editor'

/** Problems a workflow alone cannot have solved: the run setup supplies these. They never stop publishing. */
const SUPPLIED_AT_START = new Set(['NO_PREDICTION_CONTRACT', 'GROUP_REQUIRED'])
export const suppliedLater = (d: Diagnostic) => SUPPLIED_AT_START.has(d.code)
export const isProblem = (d: Diagnostic) => d.severity === 'error' && !suppliedLater(d)

export function diagnosticText(d: Diagnostic): string {
  if (d.code === 'NO_PREDICTION_CONTRACT') return 'What to predict is supplied when you start a run.'
  if (d.code === 'GROUP_REQUIRED') return 'The group column is supplied when you start a run.'
  if (d.code === 'NO_KEY') return 'No event ID is set here. Without one in the run setup either, repeated rows are counted but not merged.'
  if (d.code === 'REQUIRED_STAGE' && !d.node_id) return `Every workflow needs one ${/“.+”/.exec(d.message)?.[0] ?? 'more'} stage. Add it.`
  return /[.!?]$/.test(d.message) ? d.message : `${d.message}.`
}

function useSettled<T>(value: T, delay: number): T {
  const [settled, setSettled] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delay)
    return () => clearTimeout(timer)
  }, [value, delay])
  return settled
}

/** The server's own check, repeated shortly after each edit. */
export function useCheck(graph: Graph, version: DatasetVersion | undefined) {
  const settled = useSettled(graph, 400)
  const query = useQuery({
    queryKey: ['validate', version?.id ?? null, settled],
    queryFn: () => call(api.POST('/api/v1/templates/validate', { body: { graph: settled, dataset_version_id: version?.id } })),
    placeholderData: (previous: Validation | undefined) => previous,
    staleTime: Infinity,
    gcTime: 60_000,
  })
  return { ...query, current: settled === graph && !query.isPlaceholderData && query.isSuccess }
}

/** The server gives no estimate while something is still to be supplied, so add up what the registry says. */
export function estimate(graph: Graph, registry: Registry, check: Validation | undefined) {
  const specs = graph.nodes.map((n) => specOf(registry, n.kind))
  return {
    cost: check?.estimated_cost_units ?? specs.reduce((sum, s) => sum + (s?.cost_units ?? 0), 0),
    seconds: check?.estimated_max_seconds ?? specs.reduce((sum, s) => sum + (s?.timeout_seconds ?? 0), 0),
  }
}

export const minutes = (seconds: number) => (seconds < 3600 ? `${Math.ceil(seconds / 60)} min` : duration(seconds))

/** A stage's name, numbered when the workflow has several of its kind. */
export function stageTitle(graph: Graph, registry: Registry, id: string): string {
  const node = graph.nodes.find((n) => n.id === id)
  if (!node) return id
  const same = graph.nodes.filter((n) => n.kind === node.kind)
  const title = specOf(registry, node.kind)?.title ?? node.kind
  return same.length > 1 ? `${title} ${same.indexOf(node) + 1}` : title
}
