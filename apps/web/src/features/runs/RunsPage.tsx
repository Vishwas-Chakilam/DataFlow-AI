import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { queries } from '../../api/queries'
import type { RunListItem, RunStatus } from '../../api/types'
import { useCurrentProject, useSession } from '../../app/session'
import { ago, duration, secondsBetween } from '../../components/format'
import { Empty, Load, PageHead, Segmented, Status } from '../../components/ui'
import { canEdit, RUN_STATUS } from '../../components/words'
import './runs.css'

const FILTERS: Record<string, { label: string; status: RunStatus[] }> = {
  active: { label: 'In progress', status: ['pending', 'running', 'pausing', 'cancelling'] },
  review: { label: 'Waiting for review', status: ['waiting_review'] },
  paused: { label: 'Paused', status: ['paused'] },
  finished: { label: 'Finished', status: ['completed', 'completed_partial'] },
  failed: { label: 'Failed', status: ['failed'] },
  stopped: { label: 'Stopped', status: ['cancelled'] },
}
const [PAGE, MOST] = [50, 200]

export function RunsPage() {
  const { role } = useSession()
  const project = useCurrentProject()
  const { data: projects } = useQuery(queries.projects())
  const [params, setParams] = useSearchParams()
  const [q, filter, everywhere] = [params.get('q') ?? '', FILTERS[params.get('status') ?? ''], params.get('in') === 'all']
  const [limit, setLimit] = useState(PAGE)
  const set = (name: string, value: string) => {
    setLimit(PAGE)
    setParams((now) => { const next = new URLSearchParams(now); if (value) next.set(name, value); else next.delete(name); return next }, { replace: true })
  }
  const runs = useQuery({
    ...queries.runs({ project_id: everywhere ? undefined : project?.id, status: filter?.status, q: q || undefined, limit }),
    enabled: everywhere || Boolean(project) || projects?.length === 0, placeholderData: keepPreviousData,
  })
  const filtered = Boolean(q || filter)
  const start = canEdit(role) && project && <Link className="btn primary" to={`/projects/${project.id}`}>Go to your data</Link>

  return (
    <div className="page">
      <title>Runs · DataFlowAI</title>
      <PageHead title="Runs" lead={everywhere || !project ? 'Every run in your organization, newest first.' : <>Runs in <span className="wrap">{project.name}</span>, newest first.</>} />
      <div className="toolbar" role="search">
        <SearchBox value={q} onChange={(value) => set('q', value)} />
        <select aria-label="Status" value={params.get('status') ?? ''} onChange={(e) => set('status', e.target.value)}>
          <option value="">Any status</option>
          {Object.entries(FILTERS).map(([key, f]) => <option key={key} value={key}>{f.label}</option>)}
        </select>
        {project && <Segmented name="scope" legend="Show runs in" hideLegend value={everywhere ? 'all' : 'project'} onChange={(v) => set('in', v === 'all' ? 'all' : '')} options={[{ value: 'project', label: 'This project' }, { value: 'all', label: 'All projects' }]} />}
      </div>
      <Load query={runs} rows={6}>
        {(list) => list.length === 0 ? (
          filtered ? (
            <Empty icon="search" title="No runs match" action={<button type="button" className="btn" onClick={() => setParams(everywhere ? { in: 'all' } : {}, { replace: true })}>Clear the search and filter</button>}>
              Search looks at file names and run IDs{everywhere ? '.' : ' in this project. Runs in other projects may match.'}
            </Empty>
          ) : <Empty icon="runs" title="No runs yet" action={start}>A run checks, cleans and explores one file, and records every step. Upload a file to start one.</Empty>
        ) : (
          <>
            <ul className="rows run-rows">
              {list.map((r) => <Row key={r.id} run={r} project={everywhere ? projects?.find((p) => p.id === r.project_id)?.name : undefined} />)}
            </ul>
            {list.length === limit && (limit < MOST
              ? <button type="button" className="btn run-more" disabled={runs.isFetching} onClick={() => setLimit(MOST)}>Show more</button>
              : <p className="hint run-more">Showing the newest {MOST} runs. Search or filter to find older ones.</p>)}
          </>
        )}
      </Load>
    </div>
  )
}

function Row({ run, project }: { run: RunListItem; project?: string }) {
  const took = run.started_at && run.finished_at ? duration(secondsBetween(run.started_at, run.finished_at)) : null
  return (
    <li>
      <div className="grow">
        <Link className="title" to={`/runs/${run.id}`}>{run.dataset_name}</Link> <span className="muted">version {run.dataset_version}</span>
        <p className="sub">
          {run.title ?? (run.has_prediction_contract ? 'Prediction' : 'Description')}, {{ luna: 'planned by Luna', template: 'from a workflow', models: 'chosen models' }[run.mode]}. {run.created_by}, {ago(run.created_at)}{project && <>, in <span className="wrap">{project}</span></>}
        </p>
        {run.error_message && <p className="sub wrap">{run.error_message}</p>}
      </div>
      <div className="run-end"><Status small label={RUN_STATUS[run.status]} />{took && <span className="muted">{took}</span>}</div>
    </li>
  )
}

/** Searches shortly after typing stops, and follows the address when it changes elsewhere. */
function SearchBox({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const [text, setText] = useState(value)
  const [known, setKnown] = useState(value)
  if (known !== value) { setKnown(value); if (text.trim() !== value) setText(value) }
  useEffect(() => {
    if (text.trim() === value) return
    const timer = setTimeout(() => onChange(text.trim()), 300)
    return () => clearTimeout(timer)
  })
  return <input type="search" aria-label="Search by file name or run ID" placeholder="File name or run ID" maxLength={100} value={text} onChange={(e) => setText(e.target.value)} />
}
