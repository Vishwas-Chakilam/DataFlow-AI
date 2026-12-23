import { queryOptions } from '@tanstack/react-query'
import { api, call } from '../../api/client'
import type { components } from '../../api/schema'

export type ControlTotal = components['schemas']['ControlTotal']

const comparison = (runId: string) => call(api.GET('/api/v1/runs/{run_id}/comparison', { params: { path: { run_id: runId } } }))
export type Comparison = NonNullable<Awaited<ReturnType<typeof comparison>>>

/** What changed since the earlier run this one was started from. Null when there is no earlier run. */
export const comparisonQuery = (runId: string) => queryOptions({
  queryKey: ['run', runId, 'comparison'],
  queryFn: () => comparison(runId),
})
