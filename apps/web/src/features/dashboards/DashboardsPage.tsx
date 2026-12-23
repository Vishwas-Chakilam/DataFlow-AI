import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import { useCurrentProject, useSession } from '../../app/session'
import { ago, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, Empty, ErrorNote, Field, Load, PageHead } from '../../components/ui'
import { canEdit } from '../../components/words'

export function DashboardsPage() {
  const edit = canEdit(useSession().role)
  const project = useCurrentProject()
  const dashboards = useQuery(queries.dashboards())
  const [creating, setCreating] = useState(false)
  const make = edit && project && <button type="button" className="btn primary" onClick={() => setCreating(true)}><Icon name="plus" size={16} />New dashboard</button>
  return (
    <div className="page">
      <title>Dashboards · DataFlowAI</title>
      <PageHead title="Dashboards" lead="Charts you want to keep an eye on. They move to the newest data by themselves.">{Boolean(dashboards.data?.length) && make}</PageHead>
      <Load query={dashboards}>
        {(all) => all.length === 0 ? (
          <Empty icon="dashboard" title="No dashboards yet" action={make || undefined}>{edit ? 'Open the findings of a run and choose “Dashboard” under a chart to keep it here.' : 'An analyst in your organization can make the first one.'}</Empty>
        ) : (
          <ul className="rows">
            {all.map((d) => (
              <li key={d.id}>
                <span className="tile"><Icon name="dashboard" /></span>
                <div className="grow"><Link className="title" to={`/dashboards/${d.id}`}>{d.name}</Link><p className="sub">{d.project_name}, {plural(d.tile_count, 'chart')}</p></div>
                <span className="muted">Changed {ago(d.updated_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </Load>
      {creating && project && <NewDashboard projectId={project.id} projectName={project.name} onClose={() => setCreating(false)} />}
    </div>
  )
}

function NewDashboard({ projectId, projectName, onClose }: { projectId: string; projectName: string; onClose: () => void }) {
  const client = useQueryClient()
  const navigate = useNavigate()
  const [name, setName] = useState('')
  const create = useMutation({
    mutationFn: () => call(api.POST('/api/v1/dashboards', { body: { project_id: projectId, name: name.trim() } })),
    onSuccess: (board) => { void client.invalidateQueries({ queryKey: ['dashboards'] }); void navigate(`/dashboards/${board.id}`) },
  })
  return (
    <Dialog title="New dashboard" onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); create.mutate() }}>
        <Field label="Name" hint={`It is made in the project ${projectName}.`}>{(p) => <input {...p} maxLength={120} placeholder="Monthly sales" value={name} onChange={(e) => setName(e.target.value)} />}</Field>
        {create.isError && <ErrorNote error={create.error} />}
        <div className="actions"><button type="submit" className="btn primary" disabled={!name.trim() || create.isPending}>Create dashboard</button><button type="button" className="btn quiet" onClick={onClose}>Cancel</button></div>
      </form>
    </Dialog>
  )
}
