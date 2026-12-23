import { keepPreviousData, queryOptions, type QueryClient } from '@tanstack/react-query'
import { api, call, setCsrfToken } from './client'
import { ApiError } from './errors'
import { ENDED_RUN } from '../components/words'
import type { RunStatus, Session } from './types'

/** Views come from the stage that writes them; a stage ending is what makes them worth fetching again. */
export const VIEW_BY_KIND = {
  profile: 'profile', standardize: 'cleaning', deduplicate: 'cleaning', missing: 'missingness', explore: 'insights',
  segment: 'segments', train: 'model', export: 'parity', publish: 'summary',
} as const satisfies Record<string, string>
export type ViewName = (typeof VIEW_BY_KIND)[keyof typeof VIEW_BY_KIND]

export function rememberSession(session: Session): Session {
  setCsrfToken(session.csrf_token)
  return session
}

/** Everything read for one person is dropped before another person's session begins. */
export function startSession(client: QueryClient, session: Session | null) {
  client.setQueryData(queries.session().queryKey, session && rememberSession(session))
  client.removeQueries({ predicate: (q) => !['session', 'auth-options', 'link'].includes(String(q.queryKey[0])) })
}

export const queries = {
  authOptions: () => queryOptions({ queryKey: ['auth-options'], queryFn: () => call(api.GET('/api/v1/auth/options')), staleTime: 60_000 }),
  /** What a one-time link is for. The token travels in the body, so no address or log holds it. */
  link: (token: string) => queryOptions({
    queryKey: ['link', token], queryFn: () => call(api.POST('/api/v1/auth/link', { body: { token } })), staleTime: Infinity, gcTime: 0,
  }),

  session: () => queryOptions({
    queryKey: ['session'],
    staleTime: 60_000,
    queryFn: async (): Promise<Session | null> => {
      try {
        return rememberSession(await call(api.GET('/api/v1/session')))
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) return null
        throw error
      }
    },
  }),

  capabilities: () => queryOptions({ queryKey: ['capabilities'], queryFn: () => call(api.GET('/api/v1/capabilities')), staleTime: Infinity }),
  registry: () => queryOptions({ queryKey: ['registry'], queryFn: () => call(api.GET('/api/v1/registry')), staleTime: Infinity }),
  projects: () => queryOptions({ queryKey: ['projects'], queryFn: () => call(api.GET('/api/v1/projects')) }),

  datasets: (projectId: string) => queryOptions({
    queryKey: ['datasets', projectId],
    queryFn: () => call(api.GET('/api/v1/projects/{project_id}/datasets', { params: { path: { project_id: projectId } } })),
    refetchInterval: (query) => (query.state.data?.some((d) => d.status === 'inspecting') ? 1200 : false),
  }),

  /** The server returns the same job while the files are the same, so asking again costs nothing. */
  joinSuggestions: (projectId: string, files: string[]) => queryOptions({
    queryKey: ['join-suggestions', projectId, files],
    queryFn: () => call(api.POST('/api/v1/projects/{project_id}/joins/suggestions', { params: { path: { project_id: projectId } } })),
    staleTime: 60_000, retry: false,
  }),
  joinJob: (jobId: string) => queryOptions({
    queryKey: ['join-job', jobId],
    queryFn: () => call(api.GET('/api/v1/joins/{job_id}', { params: { path: { job_id: jobId } } })),
    refetchInterval: (query) => (query.state.data?.status === 'queued' ? 1000 : false),
  }),
  joinSample: (jobId: string) => queryOptions({
    queryKey: ['join-job', jobId, 'sample'], retry: false, gcTime: 0,
    queryFn: () => call(api.GET('/api/v1/joins/{job_id}/sample', { params: { path: { job_id: jobId } } })),
  }),
  joins: (projectId: string) => queryOptions({
    queryKey: ['joins', projectId],
    queryFn: () => call(api.GET('/api/v1/projects/{project_id}/joins', { params: { path: { project_id: projectId } } })),
    refetchInterval: (query) => (query.state.data?.building.some((b) => b.status === 'queued') ? 1500 : false),
  }),
  combinedFrom: (versionId: string) => queryOptions({
    queryKey: ['combined-from', versionId], staleTime: 0,
    queryFn: () => call(api.GET('/api/v1/dataset-versions/{version_id}/combined', { params: { path: { version_id: versionId } } })),
  }),
  dataset: (versionId: string) => queryOptions({
    queryKey: ['dataset', versionId],
    queryFn: () => call(api.GET('/api/v1/dataset-versions/{version_id}', { params: { path: { version_id: versionId } } })),
  }),
  algorithms: () => queryOptions({ queryKey: ['algorithms'], queryFn: () => call(api.GET('/api/v1/algorithms')), staleTime: Infinity }),
  /** Which models a dataset supports. Asked again while the answer is being worked out. */
  modelIdeas: (versionId: string) => queryOptions({
    queryKey: ['model-ideas', versionId],
    queryFn: () => call(api.GET('/api/v1/dataset-versions/{version_id}/model-ideas', { params: { path: { version_id: versionId } } })),
    refetchInterval: (query) => (query.state.data?.status === 'working' ? 2000 : false),
  }),

  deletion: (versionId: string) => queryOptions({
    queryKey: ['deletion', versionId],
    queryFn: () => call(api.GET('/api/v1/dataset-versions/{version_id}/deletion', { params: { path: { version_id: versionId } } })),
    refetchInterval: (query) => (query.state.data?.status === 'completed' ? false : 1200),
  }),

  runs: (filter: { project_id?: string; status?: RunStatus[]; mode?: 'luna' | 'template' | 'models'; q?: string; limit?: number }) => queryOptions({
    queryKey: ['runs', filter],
    queryFn: () => call(api.GET('/api/v1/runs', { params: { query: filter } })),
    refetchInterval: 8000,
  }),

  run: (runId: string) => queryOptions({
    queryKey: ['run', runId],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}', { params: { path: { run_id: runId } } })),
  }),
  attempts: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'attempts'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/attempts', { params: { path: { run_id: runId } } })),
  }),
  timeline: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'timeline'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/timeline', { params: { path: { run_id: runId } } })),
    refetchInterval: (query) => (query.state.data && ENDED_RUN.has(query.state.data.status as RunStatus) ? false : 3000),
  }),
  artifacts: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'artifacts'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/artifacts', { params: { path: { run_id: runId } } })),
  }),
  profile: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'profile'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/profile', { params: { path: { run_id: runId } } })),
  }),
  cleaning: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'cleaning'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/cleaning', { params: { path: { run_id: runId } } })),
  }),
  missingness: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'missingness'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/missingness', { params: { path: { run_id: runId } } })),
  }),
  insights: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'insights'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/insights', { params: { path: { run_id: runId } } })),
  }),
  segments: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'segments'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/segments', { params: { path: { run_id: runId } } })),
  }),
  model: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'model'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/model', { params: { path: { run_id: runId } } })),
  }),
  parity: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'parity'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/parity', { params: { path: { run_id: runId } } })),
  }),
  summary: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'summary'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/summary', { params: { path: { run_id: runId } } })),
  }),

  /** One question about a run. Asked for again until the worker has answered. */
  exploration: (id: string) => queryOptions({
    queryKey: ['exploration', id],
    queryFn: () => call(api.GET('/api/v1/explorations/{exploration_id}', { params: { path: { exploration_id: id } } })),
    refetchInterval: (query) => (query.state.data && ['queued', 'running'].includes(query.state.data.status) ? 700 : false),
  }),
  dashboards: (projectId?: string) => queryOptions({
    queryKey: ['dashboards', projectId ?? 'all'],
    queryFn: () => call(api.GET('/api/v1/dashboards', { params: { query: { project_id: projectId } } })),
  }),
  dashboard: (id: string) => queryOptions({
    queryKey: ['dashboard', id],
    queryFn: () => call(api.GET('/api/v1/dashboards/{dashboard_id}', { params: { path: { dashboard_id: id } } })),
    refetchInterval: (query) => (query.state.data?.tiles.some((t) => t.status === 'updating') ? 1500 : 30_000),
  }),

  templates: () => queryOptions({ queryKey: ['templates'], queryFn: () => call(api.GET('/api/v1/templates')) }),
  template: (id: string) => queryOptions({
    queryKey: ['template', id],
    queryFn: () => call(api.GET('/api/v1/templates/{template_id}', { params: { path: { template_id: id } } })),
  }),

  people: () => queryOptions({ queryKey: ['people'], queryFn: () => call(api.GET('/api/v1/people')) }),
  connections: () => queryOptions({
    queryKey: ['connections'],
    queryFn: () => call(api.GET('/api/v1/connections')),
    refetchInterval: (query) => (query.state.data?.connections.some((c) => c.check_status === 'running') ? 1500 : false),
  }),
  tables: (connectionId: string) => queryOptions({
    queryKey: ['connections', connectionId, 'tables'],
    queryFn: () => call(api.GET('/api/v1/connections/{connection_id}/tables', { params: { path: { connection_id: connectionId } } })),
  }),
  sources: (projectId: string) => queryOptions({
    queryKey: ['sources', projectId],
    queryFn: () => call(api.GET('/api/v1/projects/{project_id}/sources', { params: { path: { project_id: projectId } } })),
    refetchInterval: (query) => (query.state.data?.some((s) => s.last_import?.status === 'queued' || s.last_import?.status === 'running') ? 1500 : 15_000),
  }),
  imports: (sourceId: string) => queryOptions({
    queryKey: ['imports', sourceId],
    queryFn: () => call(api.GET('/api/v1/sources/{source_id}/imports', { params: { path: { source_id: sourceId } } })),
  }),
  triggers: (projectId: string) => queryOptions({
    queryKey: ['triggers', projectId],
    queryFn: () => call(api.GET('/api/v1/projects/{project_id}/triggers', { params: { path: { project_id: projectId } } })),
    refetchInterval: (query) => (query.state.data?.some((t) => t.last_firing?.status === 'queued' || t.last_firing?.status === 'running') ? 2000 : 15_000),
  }),
  runMemories: (runId: string) => queryOptions({
    queryKey: ['run', runId, 'memories'],
    queryFn: () => call(api.GET('/api/v1/runs/{run_id}/memories', { params: { path: { run_id: runId } } })),
  }),
  memory: (id: string) => queryOptions({
    queryKey: ['memories', 'one', id],
    queryFn: () => call(api.GET('/api/v1/memories/{memory_id}', { params: { path: { memory_id: id } } })),
  }),
  memorySearch: (projectId: string, q: string) => queryOptions({
    queryKey: ['memories', 'search', projectId, q],
    queryFn: () => call(api.GET('/api/v1/projects/{project_id}/memories/search', { params: { path: { project_id: projectId }, query: { q } } })),
  }),
  memorySettings: () => queryOptions({ queryKey: ['memory-settings'], queryFn: () => call(api.GET('/api/v1/memory/settings')) }),
  memoryStores: () => queryOptions({
    queryKey: ['memory-stores'],
    queryFn: () => call(api.GET('/api/v1/memory/stores')),
    // Filling and emptying a store happen in the background; a store that is settled is looked at less often.
    refetchInterval: (query) => (query.state.data?.some((s) => s.status !== 'active' || s.to_send > 0 || s.to_remove > 0) ? 2000 : 20_000),
  }),

  skills: () => queryOptions({ queryKey: ['skills'], queryFn: () => call(api.GET('/api/v1/skills')) }),
  skill: (id: string) => queryOptions({
    queryKey: ['skills', id],
    queryFn: () => call(api.GET('/api/v1/skills/{skill_id}', { params: { path: { skill_id: id } } })),
  }),
  plugins: () => queryOptions({ queryKey: ['plugins'], queryFn: () => call(api.GET('/api/v1/plugins')) }),
  plugin: (id: string) => queryOptions({
    queryKey: ['plugins', id],
    queryFn: () => call(api.GET('/api/v1/plugins/{plugin_id}', { params: { path: { plugin_id: id } } })),
  }),

  system: () => queryOptions({ queryKey: ['system'], queryFn: () => call(api.GET('/api/v1/system')), refetchInterval: 5000 }),
  systemActivity: (days: number) => queryOptions({
    queryKey: ['system', 'activity', days], queryFn: () => call(api.GET('/api/v1/system/activity', { params: { query: { days } } })),
    refetchInterval: 60_000, placeholderData: keepPreviousData,
  }),
  alerts: () => queryOptions({ queryKey: ['alerts'], queryFn: () => call(api.GET('/api/v1/alerts')), refetchInterval: 20_000 }),
}

