import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useMatch, useNavigate } from 'react-router'
import { api, call } from '../api/client'
import { queries, startSession } from '../api/queries'
import type { Session } from '../api/types'
import { ago } from '../components/format'
import { Icon, Mark, type IconName } from '../components/Icon'
import { ErrorNote, Skeleton } from '../components/ui'
import { canAdminister, canAudit, canEdit, canOperate, ROLE, RUN_STATUS } from '../components/words'
import { ChangePasswordDialog } from '../features/auth/ChangePasswordDialog'
import { SignIn } from '../features/auth/SignIn'
import { NewProjectDialog } from '../features/data/NewProjectDialog'
import { lunaQueries } from '../features/luna/conversation'
import { rememberProject, SessionContext, useCurrentProject } from './session'

export function Shell() {
  const session = useQuery(queries.session())
  if (session.isPending) return <main className="page"><Skeleton rows={3} /></main>
  if (session.data === undefined) return <main className="page"><ErrorNote error={session.error} retry={() => void session.refetch()} /></main>
  if (session.data === null) return <SignIn />
  return <SessionContext value={session.data}><Workspace session={session.data} /></SessionContext>
}

function Workspace({ session }: { session: Session }) {
  const { pathname } = useLocation()
  const menu = useRef<HTMLDialogElement>(null)
  const main = useRef<HTMLElement>(null)
  // Moving between a run's tabs keeps focus on the tabs; moving to another page starts at its top.
  const page = pathname.split('/').slice(0, 3).join('/')
  const shown = useRef(page)
  useEffect(() => {
    menu.current?.close()
    if (shown.current === page) return
    shown.current = page
    main.current?.focus({ preventScroll: true })
    main.current?.scrollTo(0, 0)
    window.scrollTo(0, 0)
  }, [page, pathname])

  return (
    <div className="app">
      <a className="skip" href="#main">Skip to content</a>
      <div className="topbar">
        <button type="button" className="btn icon-only quiet" aria-label="Open menu" onClick={() => menu.current?.showModal()}><Icon name="menu" /></button>
        <Link to="/" className="brand"><Mark size={21} />DataFlowAI</Link>
      </div>
      <dialog ref={menu} className="menu" aria-label="Menu" onClick={(e) => { if (e.target === menu.current) menu.current.close() }}><Side session={session} /></dialog>
      <div className="side-column"><Side session={session} /></div>
      <main id="main" ref={main} tabIndex={-1}><Outlet /></main>
    </div>
  )
}

function Side({ session }: { session: Session }) {
  const navigate = useNavigate()
  const client = useQueryClient()
  const inProject = useMatch('/projects/:projectId/*')?.params.projectId
  const runId = useMatch('/runs/:runId/*')?.params.runId
  const asking = useMatch('/ask/:conversationId?')
  const chatId = asking?.params.conversationId
  const { data: chat } = useQuery({ ...lunaQueries.conversation(chatId ?? ''), enabled: Boolean(chatId) })
  const { data: run } = useQuery({ ...queries.run(runId ?? ''), enabled: Boolean(runId) })
  const { data: projects } = useQuery(queries.projects())
  const project = useCurrentProject(inProject ?? run?.project_id ?? chat?.project_id)
  const { data: recent } = useQuery({ ...queries.runs({ project_id: project?.id, limit: 6 }), enabled: Boolean(project) })
  const alerts = useQuery({ ...queries.alerts(), enabled: canOperate(session.role) })
  const open = alerts.data?.alerts.filter((a) => !a.resolved_at && !a.acknowledged_at).length
  const [creating, setCreating] = useState(false)
  const [changingPassword, setChangingPassword] = useState(false)
  const projectId = project?.id
  useEffect(() => { if (projectId) rememberProject(projectId) }, [projectId])

  const auth = useQuery(queries.authOptions())
  const signOut = useMutation({
    // A company account has a session of its own at the provider, which has to end too.
    mutationFn: async () => auth.data?.mode === 'oidc' ? (await call(api.POST('/api/v1/auth/oidc/logout'))).redirect_url : void await call(api.DELETE('/api/v1/session')),
    onSuccess: (elsewhere) => {
      if (elsewhere) { window.location.assign(elsewhere); return }
      startSession(client, null)
    },
  })

  return (
    <div className="side">
      <Link to="/" className="brand"><Mark size={21} />DataFlowAI</Link>
      {project && (
        <div className="project-switch">
          <label className="sr-only" htmlFor="project">Project</label>
          <select id="project" value={project.id} onChange={(e) => { rememberProject(e.target.value); void navigate(asking ? '/ask' : `/projects/${e.target.value}`) }}>
            {projects?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
          {canEdit(session.role) && <button type="button" className="btn icon-only quiet" aria-label="New project" title="New project" onClick={() => setCreating(true)}><Icon name="plus" /></button>}
        </div>
      )}
      <nav aria-label="Main">
        {project && <Item to="/ask" icon="spark">Ask Luna</Item>}
        {project && <Item to={`/projects/${project.id}`} icon="data">Data</Item>}
        <Item to="/models" icon="train">Models</Item>
        <Item to="/runs" icon="runs" end>Runs</Item>
        <Item to="/dashboards" icon="dashboard">Dashboards</Item>
        <Item to="/workflows" icon="workflow">Workflows</Item>
        <Item to="/memory" icon="memory">Memory</Item>
      </nav>
      <nav aria-label="Set up" className="group">
        <h2>Set up</h2>
        {canEdit(session.role) && <Item to="/integrations" icon="plug">Integrations</Item>}
        <Item to="/skills" icon="skill">Skills</Item>
        <Item to="/plugins" icon="plugin">Plugins</Item>
        {canAdminister(session.role) && <Item to="/people" icon="people">People</Item>}
        {canOperate(session.role) && <Item to="/system" icon="gauge" count={open}>System</Item>}
        {canAudit(session.role) && <Item to="/audit" icon="audit">Audit log</Item>}
        <Item to="/settings" icon="standardize">Settings</Item>
      </nav>
      {recent && recent.length > 0 && (
        <nav aria-label="Recent runs" className="recent">
          <h2>Recent runs</h2>
          {recent.map((r) => {
            const label = RUN_STATUS[r.status]
            return (
              <NavLink key={r.id} to={`/runs/${r.id}`}>
                <span className={`tone-${label.tone}`} title={label.word}><Icon name={label.icon} size={15} /></span>
                <span className="name">{r.dataset_name}</span>
                <span className="muted">{ago(r.created_at)}</span>
                <span className="sr-only">{label.word}</span>
              </NavLink>
            )
          })}
        </nav>
      )}
      <div className="person">
        <div><strong>{session.display_name}</strong><span className="muted">{ROLE[session.role]}, {session.tenant_name}</span></div>
        {auth.data?.mode === 'local' && <button type="button" className="btn icon-only quiet small" aria-label="Change password" title="Change password" onClick={() => setChangingPassword(true)}><Icon name="lock" size={17} /></button>}
        <button type="button" className="btn icon-only quiet small" aria-label="Sign out" title="Sign out" disabled={signOut.isPending} onClick={() => signOut.mutate()}><Icon name="signout" size={17} /></button>
      </div>
      {changingPassword && <ChangePasswordDialog onClose={() => setChangingPassword(false)} />}
      {creating && <NewProjectDialog onClose={() => setCreating(false)} />}
    </div>
  )
}

const Item = ({ to, icon, children, end, count }: { to: string; icon: IconName; children: string; end?: boolean; count?: number }) => (
  <NavLink to={to} end={end}><Icon name={icon} />{children}{count ? <span className="nav-count">{count}<span className="sr-only"> new {count === 1 ? 'alert' : 'alerts'}</span></span> : null}</NavLink>
)
