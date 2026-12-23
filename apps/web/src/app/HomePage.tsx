import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Navigate } from 'react-router'
import { queries } from '../api/queries'
import { Aurora, Load } from '../components/ui'
import { canEdit } from '../components/words'
import { NewProjectDialog } from '../features/data/NewProjectDialog'
import { useCurrentProject, useSession } from './session'

export function HomePage() {
  const { role } = useSession()
  const projects = useQuery(queries.projects())
  const current = useCurrentProject()
  const [creating, setCreating] = useState(false)
  return (
    <div className="page">
      <title>DataFlowAI</title>
      <Load query={projects}>
        {() => current ? <Navigate replace to="/ask" /> : (
          <Aurora className="hero">
            <h1>Start with a project</h1>
            <p className="lead">A project keeps files and the runs made from them together. {canEdit(role) ? 'Name it after the question or the team.' : 'Ask an analyst in your organization to create the first one.'}</p>
            {canEdit(role) && <div className="actions"><button type="button" className="btn primary" onClick={() => setCreating(true)}>Create a project</button></div>}
          </Aurora>
        )}
      </Load>
      {creating && <NewProjectDialog onClose={() => setCreating(false)} />}
    </div>
  )
}
