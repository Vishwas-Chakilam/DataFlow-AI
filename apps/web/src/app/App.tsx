import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createBrowserRouter, Link, redirect, useRouteError } from 'react-router'
import { RouterProvider } from 'react-router/dom'
import { ApiError } from '../api/errors'
import { queries } from '../api/queries'
import { Empty, Skeleton } from '../components/ui'
import { JoinPage } from '../features/auth/JoinPage'
import { DashboardPage } from '../features/dashboards/DashboardPage'
import { DashboardsPage } from '../features/dashboards/DashboardsPage'
import { ProjectPage } from '../features/data/ProjectPage'
import { LunaPage } from '../features/luna/LunaPage'
import { ModelsPage } from '../features/models/ModelsPage'
import { NewRunPage } from '../features/newrun/NewRunPage'
import { RunPage } from '../features/run/RunPage'
import { AuditPage } from '../features/operations/AuditPage'
import { SystemPage } from '../features/operations/SystemPage'
import { PeoplePage } from '../features/people/PeoplePage'
import { DashboardReport, RunReport } from '../features/report/ReportPage'
import { RunsPage } from '../features/runs/RunsPage'
import { SettingsPage } from '../features/settings'
import { IntegrationsPage } from '../features/integrations/IntegrationsPage'
import { HomePage } from './HomePage'
import { Shell } from './Shell'

/** A request that finds the session gone sends the page back to sign-in, wherever it was. */
function onError(error: unknown) {
  if (error instanceof ApiError && error.status === 401) client.setQueryData(queries.session().queryKey, null)
}

declare module '@tanstack/react-query' {
  interface Register {
    /** `checksPassword`: a 401 here can mean a wrong password, not that the session ended. */
    mutationMeta: { checksPassword?: boolean }
  }
}

const client: QueryClient = new QueryClient({
  queryCache: new QueryCache({ onError }),
  mutationCache: new MutationCache({ onError: (error, _variables, _result, mutation) => { if (!mutation.meta?.checksPassword) onError(error) } }),
  defaultOptions: {
    queries: {
      staleTime: 5000,
      retry: (failures, error) => failures < 2 && error instanceof ApiError && (error.status === 0 || error.status >= 500),
    },
  },
})

/** A new release replaces the files a page left open would ask for next, so loading again is the way forward. */
function PageError() {
  const error = useRouteError()
  const outdated = error instanceof TypeError && /import|module/i.test(error.message)
  return (
    <Empty icon="alert" title={outdated ? 'DataFlowAI was updated' : 'This page stopped working'}
      action={<button type="button" className="btn primary" onClick={() => window.location.reload()}>Load the page again</button>}>
      {outdated ? 'Load the page again to use the new version.' : 'Your data and runs are safe on the server. Load the page again to continue.'}
    </Empty>
  )
}

function NotFound() {
  return (
    <Empty icon="search" title="This page does not exist" action={<Link className="btn primary" to="/">Go to the start</Link>}>
      <title>Not found · DataFlowAI</title>
      The address may be wrong, or the item was deleted.
    </Empty>
  )
}

const router = createBrowserRouter([{
  path: 'join',
  element: <JoinPage />,
  errorElement: <PageError />,
}, {
  element: <Shell />,
  errorElement: <PageError />,
  hydrateFallbackElement: <main className="page"><Skeleton rows={3} /></main>,
  children: [{
    errorElement: <PageError />,
    children: [
      { index: true, element: <HomePage /> },
      { path: 'ask/:conversationId?', element: <LunaPage /> },
      { path: 'projects/:projectId', element: <ProjectPage /> },
      { path: 'projects/:projectId/new-run', element: <NewRunPage /> },
      { path: 'models', element: <ModelsPage /> },
      { path: 'runs', element: <RunsPage /> },
      { path: 'runs/:runId/report', element: <RunReport /> },
      { path: 'runs/:runId/:tab?', element: <RunPage /> },
      { path: 'dashboards', element: <DashboardsPage /> },
      { path: 'dashboards/:dashboardId', element: <DashboardPage /> },
      { path: 'dashboards/:dashboardId/report', element: <DashboardReport /> },
      { path: 'workflows', lazy: async () => ({ Component: (await import('../features/builder/WorkflowsPage')).WorkflowsPage }) },
      { path: 'workflows/:templateId', lazy: async () => ({ Component: (await import('../features/builder/BuilderPage')).BuilderPage }) },
      { path: 'integrations', element: <IntegrationsPage /> },
      { path: 'memory', lazy: async () => ({ Component: (await import('../features/memory/MemoryPage')).MemoryPage }) },
      { path: 'skills', lazy: async () => ({ Component: (await import('../features/skills/SkillsPage')).SkillsPage }) },
      { path: 'skills/:skillId', lazy: async () => ({ Component: (await import('../features/skills/SkillPage')).SkillPage }) },
      { path: 'plugins', lazy: async () => ({ Component: (await import('../features/plugins/PluginsPage')).PluginsPage }) },
      { path: 'system', element: <SystemPage /> },
      { path: 'operations', loader: ({ request }) => redirect(`/system${new URL(request.url).search}`) }, // its earlier address
      { path: 'audit', element: <AuditPage /> },
      { path: 'people', element: <PeoplePage /> },
      { path: 'settings', element: <SettingsPage /> },
      { path: '*', element: <NotFound /> },
    ],
  }],
}])

export const App = () => <QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>
