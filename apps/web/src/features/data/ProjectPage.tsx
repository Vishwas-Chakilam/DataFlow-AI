import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useParams } from 'react-router'
import { queries } from '../../api/queries'
import type { DatasetVersion } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, bytes, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Aurora, Dialog, Empty, Load, PageHead, Status } from '../../components/ui'
import { canEdit, RUN_STATUS } from '../../components/words'
import { AutomaticRuns } from '../integrations/AutomaticRuns'
import { Imports } from '../integrations/Imports'
import { CombineFiles } from './combine/CombineFiles'
import { BuildingNote } from './combine/CombinedNote'
import { useJoins } from './combine/useJoins'
import { DatasetRow } from './DatasetRow'
import { DeletionReceipt } from './DeleteDialog'
import { UploadZone } from './UploadZone'
import './data.css'
import './combine/combine.css'

const STEPS = [
  ['Upload', 'Add one table. The original is kept as it is.'],
  ['Describe', 'Say what one event is and, if you want a prediction, what to predict.'],
  ['Run', 'Follow each stage and check every number.'],
] as const

export function ProjectPage() {
  const { projectId = '' } = useParams()
  const session = useSession()
  const projects = useQuery(queries.projects())
  const datasets = useQuery(queries.datasets(projectId))
  const joins = useJoins(projectId, datasets.data)
  const runs = useQuery(queries.runs({ project_id: projectId, limit: 5 }))
  const [receipt, setReceipt] = useState<DatasetVersion | null>(null)
  const project = projects.data?.find((p) => p.id === projectId)
  const edit = canEdit(session.role)

  if (projects.data && !project) return <div className="page"><Empty icon="search" title="This project does not exist" action={<Link className="btn primary" to="/">Go to your data</Link>}>It may belong to another organization, or the address may be wrong.</Empty></div>
  return (
    <div className="page">
      <title>{`${project?.name ?? 'Data'} · DataFlowAI`}</title>
      <PageHead title={project?.name ?? 'Data'} lead={`${session.tenant_name} uses ${bytes(session.used_bytes)} of ${bytes(session.quota_bytes)} of storage.`} />
      <Load query={datasets}>
        {(all) => {
          const versions = all.filter((v) => v.status !== 'deleted')
          const deleted = all.filter((v) => v.status === 'deleted')
          return <>
            {all.length === 0 && (
              <Aurora className="first-use">
                <h2>{edit ? 'Bring one table. See what it can tell you.' : 'No data here yet'}</h2>
                {edit
                  ? <ol className="steps">{STEPS.map(([title, text], i) => <li key={title}><span className="muted">0{i + 1}</span><strong>{title}</strong><span className="lead">{text}</span></li>)}</ol>
                  : <p className="lead">An analyst in your organization can upload the first file.</p>}
              </Aurora>
            )}
            {edit && <UploadZone projectId={projectId} compact={versions.length > 0} />}
            {versions.length > 0 && (
              <section className="section">
                <header><h2>Files</h2>{edit && <CombineFiles projectId={projectId} versions={versions} />}</header>
                {joins?.building.map((b) => <BuildingNote key={b.id} building={b} />)}
                <ul className="datasets">{versions.map((v) => <DatasetRow key={v.id} version={v} projectId={projectId} combined={joins?.combined.find((c) => c.dataset_version_id === v.id)} />)}</ul>
              </section>
            )}
            {all.length > 0 && versions.length === 0 && !edit && <Empty icon="data" title="No files">All files in this project were deleted.</Empty>}
            {edit && <Imports projectId={projectId} />}
            {(edit || versions.length > 0) && <AutomaticRuns projectId={projectId} versions={versions} />}
            {runs.data && runs.data.length > 0 && (
              <section className="section">
                <header><h2>Latest runs</h2><Link to={`/runs?project=${projectId}`}>All runs</Link></header>
                <ul className="rows">
                  {runs.data.map((r) => (
                    <li key={r.id}>
                      <div className="grow">
                        <Link className="title" to={`/runs/${r.id}`}>{r.dataset_name}, version {r.dataset_version}</Link>
                        <p className="sub">{r.has_prediction_contract ? 'With a prediction' : 'Descriptive'}, started by {r.created_by} {ago(r.created_at)}</p>
                      </div>
                      <Status label={RUN_STATUS[r.status]} small />
                    </li>
                  ))}
                </ul>
              </section>
            )}
            {deleted.length > 0 && (
              <details className="section">
                <summary>{plural(deleted.length, 'deleted file')}</summary>
                <ul className="rows">
                  {deleted.map((v) => (
                    <li key={v.id}><Icon name="trash" size={16} /><span className="grow wrap">{v.dataset_name}, version {v.number}</span>
                      <button type="button" className="btn small" onClick={() => setReceipt(v)}>See receipt</button></li>
                  ))}
                </ul>
              </details>
            )}
          </>
        }}
      </Load>
      {receipt && <Dialog title="Deletion receipt" onClose={() => setReceipt(null)}><DeletionReceipt version={receipt} /></Dialog>}
    </div>
  )
}
