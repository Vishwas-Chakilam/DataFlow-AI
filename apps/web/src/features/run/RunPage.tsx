import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'
import { ApiError } from '../../api/errors'
import { queries } from '../../api/queries'
import type { Registry, Run } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, duration, secondsBetween } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, Empty, ErrorNote, Note, PageHead, Segmented, Skeleton, Status } from '../../components/ui'
import { canEdit, RUN_STATUS } from '../../components/words'
import { ResultsTabs } from '../results'
import { Section } from '../results/parts'
import { Activity } from './Activity'
import type { Connection } from './events'
import { focusStage, hasResults, isLive, lanes, pendingCommand, titles, wasDeleted } from './logic'
import { PlanGraph, PlanList } from './PlanView'
import { PlanReasons } from './PlanReasons'
import { ReviewPanel } from './ReviewPanel'
import './run.css'
import { StageInspector } from './StageInspector'
import { TimelineTab } from './TimelineTab'
import { useCommand } from './useCommand'
import { useRunEvents } from './useRunEvents'

const POLL = 3000

export function RunPage() {
  const { runId = '' } = useParams()
  return <RunLoader key={runId} runId={runId} />
}

function RunLoader({ runId }: { runId: string }) {
  const run = useQuery(queries.run(runId))
  const registry = useQuery(queries.registry())
  if (run.data && registry.data) return <LoadedRun run={run.data} registry={registry.data} />
  const error = run.error ?? registry.error
  return (
    <div className="page">
      <title>Run · DataFlowAI</title>
      {error instanceof ApiError && (error.status === 404 || error.status === 422) ? (
        <Empty icon="search" title="This run does not exist" action={<Link className="btn primary" to="/runs">See your runs</Link>}>
          The address may be wrong, or the run belongs to another organization.
        </Empty>
      ) : error ? <ErrorNote error={error} retry={() => { void run.refetch(); void registry.refetch() }} /> : <Skeleton rows={7} />}
    </div>
  )
}

type View = 'results' | 'plan' | 'timeline' | 'activity'

function LoadedRun({ run, registry }: { run: Run; registry: Registry }) {
  const { tab } = useParams()
  const live = isLive(run)
  const titleOf = useMemo(() => titles(run, registry), [run, registry])
  const { connection, spoken } = useRunEvents(run.id, live, titleOf)
  // While the stream is down the page asks the server directly.
  useQuery({ ...queries.run(run.id), refetchInterval: live && connection === 'polling' ? POLL : false })
  // A run someone is watching stays where it is when it ends; opened later, it starts with its results.
  const [landing] = useState<View>(() => (hasResults(run) && !wasDeleted(run) ? 'results' : 'plan'))
  const view: View = tab === 'plan' || tab === 'timeline' || tab === 'activity' ? tab : tab ? 'results' : landing
  const deleted = wasDeleted(run)
  const open = live ? run.reviews.filter((r) => r.status === 'open') : []
  const command = useCommand(run)
  const link = (to: View, label: string) => (
    <Link to={`/runs/${run.id}/${to === 'results' ? 'overview' : to}`} aria-current={view === to ? 'page' : undefined}>{label}</Link>
  )
  return (
    <div className="page run-page">
      <title>{`${run.dataset_name} · ${RUN_STATUS[run.status].word} · DataFlowAI`}</title>
      <Header run={run} live={live} command={command} deleted={deleted} />
      <ConnectionNote connection={connection} />
      {run.status === 'failed' && <Note tone="attention" icon="alert">{run.error_message ?? 'The run could not continue. The plan below shows the last stage that ran.'}</Note>}
      {deleted && <Note icon="trash">The data behind this run was deleted, so its results are gone. What happened, and when, stays on record.</Note>}
      {command.error && !['approve', 'reject'].includes(command.action ?? '') ? <ErrorNote error={command.error} retry={command.clear} /> : null}
      {open.map((r) => <ReviewPanel key={r.id} run={run} review={r} registry={registry} titleOf={titleOf} command={command} />)}
      {view !== 'results' && landing === 'plan' && hasResults(run) && !deleted && (
        <Note tone={run.status === 'completed' ? 'good' : 'attention'} icon={run.status === 'completed' ? 'done' : 'alert'} action={<Link className="btn primary small" to={`/runs/${run.id}/overview`}>See the results</Link>}>{run.status === 'completed' ? 'The run has finished.' : 'The run finished, but some stages were left out.'}</Note>
      )}
      <nav className="run-views" aria-label="This run">{link('plan', 'Plan')}{link('results', 'Results')}{link('timeline', 'Timeline')}{link('activity', 'Activity')}</nav>
      {view === 'results' ? <ResultsTabs run={run} /> : view === 'timeline' ? <TimelineTab run={run} titleOf={titleOf} /> : view === 'activity' ? <Activity run={run} titleOf={titleOf} /> : <PlanTab run={run} registry={registry} titleOf={titleOf} />}
      <p className="sr-only" aria-live="polite">{spoken}</p>
    </div>
  )
}

function Header({ run, live, command, deleted }: { run: Run; live: boolean; command: ReturnType<typeof useCommand>; deleted: boolean }) {
  const { role } = useSession()
  const [stopping, setStopping] = useState(false)
  const pending = pendingCommand(run)
  const busy = command.isPending || pending !== null || run.status === 'cancelling'
  const edit = canEdit(role)
  return (
    <PageHead title={run.dataset_name} lead={<>
      <span className="run-facts">
        <Status label={RUN_STATUS[run.status]} />
        <Elapsed run={run} live={live} />
        {pending && <span className="status tone-active"><Icon name="ring" size={16} />{pending.word}</span>}
      </span>
      <span className="run-origin">Version {run.dataset_version}, {run.title ? <span className="wrap">{run.title.charAt(0).toLowerCase() + run.title.slice(1)}</span> : run.prediction_contract ? <>predicting <span className="wrap">{run.prediction_contract.target_column}</span></> : 'descriptive'}. Started by {run.created_by}, {ago(run.created_at)}.</span>
    </>}>
      {edit && live && (
        <>
          {run.status === 'paused' || run.status === 'pausing'
            ? <button type="button" className="btn" disabled={busy} onClick={() => command.send('resume')}><Icon name="play" size={16} />Resume</button>
            : <button type="button" className="btn" disabled={busy || run.status === 'pending'} onClick={() => command.send('pause')}><Icon name="pause" size={16} />Pause</button>}
          <button type="button" className="btn danger" disabled={busy && pending?.action !== 'pause' && pending?.action !== 'resume'} onClick={() => setStopping(true)}><Icon name="stop" size={16} />Stop</button>
        </>
      )}
      {hasResults(run) && !deleted && <Link className="btn" to={`/ask?run=${run.id}`}><Icon name="spark" size={16} />Ask Luna about this</Link>}
      {edit && hasResults(run) && !deleted && <Link className="btn quiet" to={`/workflows?from_run=${run.id}`}><Icon name="workflow" size={16} />Keep as a workflow</Link>}
      {edit && hasResults(run) && !deleted && run.mode !== 'models' && <Link className="btn" to={`/projects/${run.project_id}/new-run?from=${run.id}`}><Icon name="refresh" size={16} />Run again on a new file</Link>}
      {stopping && (
        <Dialog title="Stop this run?" onClose={() => setStopping(false)}>
          <p>Work in progress ends and stages that have not started are left out. Finished stages keep their results. A stopped run cannot be continued.</p>
          <div className="actions">
            <button type="button" className="btn danger primary" onClick={() => { command.send('cancel'); setStopping(false) }}>Stop the run</button>
            <button type="button" className="btn" onClick={() => setStopping(false)}>Keep it going</button>
          </div>
        </Dialog>
      )}
    </PageHead>
  )
}

/** Counts by the server's clock, so a wrong clock on this computer does not show. */
function Elapsed({ run, live }: { run: Run; live: boolean }) {
  const [now, setNow] = useState(run.server_time)
  useEffect(() => {
    if (!live) return
    const [base, seen] = [Date.parse(run.server_time), performance.now()]
    const tick = () => setNow(new Date(base + performance.now() - seen).toISOString())
    tick()
    const timer = setInterval(tick, 1000)
    return () => clearInterval(timer)
  }, [live, run.server_time])
  if (!run.started_at) return live ? <span className="muted">Waiting to start</span> : null
  const seconds = secondsBetween(run.started_at, run.finished_at ?? now)
  return <span className="muted tnum">{live ? `${duration(Math.floor(seconds))} so far` : `Took ${duration(seconds)}`}</span>
}

function ConnectionNote({ connection }: { connection: Connection }) {
  if (connection === 'reconnecting') return <Note tone="active" icon="ring">Reconnecting. The run continues on the server, and this page catches up by itself.</Note>
  if (connection === 'polling') return <Note tone="active" icon="ring">Live updates are not getting through. The page checks every few seconds instead; the run is not affected.</Note>
  return null
}

const NARROW = '(max-width: 1020px)'

function useNarrow() {
  const [narrow, setNarrow] = useState(() => matchMedia(NARROW).matches)
  useEffect(() => {
    const media = matchMedia(NARROW)
    const change = () => setNarrow(media.matches)
    media.addEventListener('change', change)
    return () => media.removeEventListener('change', change)
  }, [])
  return narrow
}

function PlanTab({ run, registry, titleOf }: { run: Run; registry: Registry; titleOf: (id: string) => string }) {
  const narrow = useNarrow()
  const [layout, setLayout] = useState<'graph' | 'list'>('graph')
  const [params, setParams] = useSearchParams()
  const picked = params.get('stage')
  const list = narrow || layout === 'list'
  // Until someone picks a stage, the page follows the one that matters most. An empty pick closes the list row.
  const selected = picked === '' ? null : run.nodes.some((n) => n.node_id === picked) ? picked : list && !isLive(run) && picked === null ? null : focusStage(run.nodes)
  const select = (id: string | null) => setParams((now) => { const next = new URLSearchParams(now); next.set('stage', id ?? ''); return next }, { replace: true, preventScrollReset: true })
  const node = run.nodes.find((n) => n.node_id === selected)
  const inspector = node && <StageInspector key={node.node_id} run={run} node={node} spec={registry.nodes.find((n) => n.kind === node.kind)} title={titleOf(node.node_id)} />
  const planning = isLive(run) && run.plan.source === 'bootstrap'
  const shared = { graph: run.plan.graph, nodes: run.nodes, titleOf, selected }
  return (
    <>
      <div className="run-plan-bar">
        {planning ? <p className="muted">Luna plans the remaining stages once the profile is ready.</p> : <p className="muted">{run.nodes.filter((n) => n.state === 'completed').length} of {run.nodes.length} stages done</p>}
        {!narrow && <Segmented name="plan-layout" legend="Show the plan as" hideLegend value={layout} onChange={setLayout} options={[{ value: 'graph', label: 'Graph' }, { value: 'list', label: 'List' }]} />}
      </div>
      {list ? <PlanList {...shared} onSelect={select}>{inspector}</PlanList> : (
        <div className={`run-split${lanes(run.plan.graph) > 3 ? ' is-wide' : ''}`}><div className="run-canvas"><PlanGraph {...shared} onSelect={select} /></div><div className="run-aside">{inspector}</div></div>
      )}
      <Section title="Why this plan"><PlanReasons run={run} registry={registry} titleOf={titleOf} /></Section>
    </>
  )
}
