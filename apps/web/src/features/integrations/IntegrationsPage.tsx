import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, useState } from 'react'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import type { Connection, ConnectionList } from '../../api/types'
import { useCurrentProject, useSession } from '../../app/session'
import { ago, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, Empty, ErrorNote, Load, Note, PageHead, Status } from '../../components/ui'
import { canConfigure, canEdit } from '../../components/words'
import { ConnectionDialog } from './ConnectionDialog'
import { ImportDialog } from './ImportDialog'
import { CHECK, findTables, isTabular, KINDS } from './logic'
import { ConfirmDialog } from './parts'
import './integrations.css'

export function IntegrationsPage() {
  const { role } = useSession()
  const admin = canConfigure(role)
  const connections = useQuery({ ...queries.connections(), enabled: canEdit(role) })
  const [adding, setAdding] = useState(false)
  if (!canEdit(role)) return <div className="page"><Empty icon="lock" title="Integrations are not part of your role">Ask an admin if you need to bring in data.</Empty></div>
  const on = connections.data?.enabled ?? false
  const add = admin && on && <button type="button" className="btn primary" onClick={() => setAdding(true)}><Icon name="plus" size={16} />Add a connection</button>
  return (
    <div className="page">
      <title>Integrations · DataFlowAI</title>
      <PageHead title="Integrations" lead="Bring in data from the places it already lives. DataFlowAI only reads from them and never changes anything there.">
        {connections.data && connections.data.connections.length > 0 && add}
      </PageHead>
      <Load query={connections}>
        {(list) => <>
          {!list.enabled && <Note tone="attention" icon="alert">{list.message}</Note>}
          {list.connections.length === 0
            ? <Empty icon="plug" title="No connections yet" action={add}>
                {admin ? 'Connect a PostgreSQL, MySQL, MariaDB or MongoDB database, an S3-compatible bucket, or a file or JSON service at a web address.' : 'Your admin adds connections. Once there is one, you can import its tables into your projects.'}
              </Empty>
            : <>
                {!admin && <p className="hint">Your admin adds connections. You can look at what they hold and import from them.</p>}
                <ul className="rows in-rows">{list.connections.map((c) => <Row key={c.id} connection={c} list={list} admin={admin} />)}</ul>
              </>}
          {admin && list.hosts.length > 0 && <Servers list={list} />}
        </>}
      </Load>
      {adding && connections.data && <ConnectionDialog hosts={connections.data.hosts} onClose={() => setAdding(false)} />}
    </div>
  )
}

function Row({ connection: c, list, admin }: { connection: Connection; list: ConnectionList; admin: boolean }) {
  const client = useQueryClient()
  const project = useCurrentProject()
  const [dialog, setDialog] = useState<'edit' | 'remove' | 'tables' | 'import' | null>(null)
  const params = { path: { connection_id: c.id } }
  const refresh = () => client.invalidateQueries({ queryKey: ['connections'] })
  const check = useMutation({ mutationFn: () => call(api.POST('/api/v1/connections/{connection_id}/check', { params })), onSuccess: refresh })
  const remove = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/connections/{connection_id}', { params })),
    onSuccess: async () => {
      setDialog(null)
      await Promise.all([refresh(), ...['sources', 'triggers'].map((key) => client.invalidateQueries({ queryKey: [key] }))])
    },
  })
  const works = c.check_status === 'ok'
  return (
    <li>
      <span className="tile"><Icon name="plug" /></span>
      <div className="grow">
        <p className="title">{c.name}</p>
        <p className="sub">{KINDS[c.kind].label}: {c.database} at {c.host}, port {c.port}{c.username && `, as ${c.username}`}</p>
        <p className="sub">{c.tls === 'verify' ? 'Encrypted' : c.tls === 'off' ? 'Not encrypted' : 'Encrypted, but the server’s identity is not checked'}. Added by {c.created_by}, {ago(c.created_at)}</p>
        {c.check_status && <p role="status"><Status label={CHECK[c.check_status]} small /></p>}
        {c.check_message && <p className={`sub ${c.check_status === 'failed' ? 'in-problem' : ''}`}>{c.check_message}</p>}
        {check.isError && <ErrorNote error={check.error} />}
      </div>
      <div className="in-actions">
        {works && project && list.enabled && <button type="button" className="btn small primary" aria-label={`Import from ${c.name}`} onClick={() => setDialog('import')}>Import</button>}
        {works && isTabular(c.kind) && <button type="button" className="btn small" aria-label={`Browse ${c.name}`} onClick={() => setDialog('tables')}>Browse</button>}
        {admin && list.enabled && <button type="button" className="btn small quiet" aria-label={`Test ${c.name}`} disabled={check.isPending || c.check_status === 'running'} onClick={() => check.mutate()}>Test</button>}
        {admin && list.enabled && <button type="button" className="btn small quiet" aria-label={`Edit ${c.name}`} onClick={() => setDialog('edit')}>Edit</button>}
        {admin && <button type="button" className="btn small quiet icon-only" aria-label={`Delete ${c.name}`} title="Delete" onClick={() => { remove.reset(); setDialog('remove') }}><Icon name="trash" size={16} /></button>}
      </div>
      {dialog === 'edit' && <ConnectionDialog hosts={list.hosts} connection={c} onClose={() => setDialog(null)} />}
      {dialog === 'tables' && <TablesDialog connection={c} onClose={() => setDialog(null)} />}
      {dialog === 'import' && project && <ImportDialog projectId={project.id} projectName={project.name} connectionId={c.id} onClose={() => setDialog(null)} />}
      {dialog === 'remove' && (
        <ConfirmDialog title={`Delete ${c.name}?`} action="Delete the connection" error={remove.error} busy={remove.isPending} onConfirm={() => remove.mutate()} onClose={() => setDialog(null)}>
          This removes the stored password and every import set up from it, in all projects. Automatic runs that use them pause. Files already imported stay.
        </ConfirmDialog>
      )}
    </li>
  )
}

function TablesDialog({ connection, onClose }: { connection: Connection; onClose: () => void }) {
  const tables = useQuery(queries.tables(connection.id))
  const [search, setSearch] = useState('')
  return (
    <Dialog sheet title={`What is in ${connection.name}`} onClose={onClose}>
      <Load query={tables}>
        {(all) => {
          const found = findTables(all, search)
          return all.length === 0 ? <p className="muted">The account cannot read any table. Ask your admin to give it access and test the connection again.</p> : <>
            <input type="search" aria-label="Find a table" placeholder="Find a table" value={search} onChange={(e) => setSearch(e.target.value)} />
            <p className="hint" role="status">{plural(found.length, 'table')} the account can read</p>
            <ul className="stack">
              {found.slice(0, 200).map((t) => (
                <li key={`${t.schema_name}.${t.table}`}>
                  <details>
                    <summary className="wrap">{t.schema_name}.{t.table}, {plural(t.columns.length, 'column')}</summary>
                    <dl className="facts">{t.columns.map((c) => <Fragment key={c.name}><dt className="wrap">{c.name}</dt><dd>{c.type}{!c.readable && ', cannot be imported'}</dd></Fragment>)}</dl>
                  </details>
                </li>
              ))}
            </ul>
            {found.length > 200 && <p className="hint">Showing the first 200. Type part of a name to find others.</p>}
          </>
        }}
      </Load>
    </Dialog>
  )
}

function Servers({ list }: { list: ConnectionList }) {
  const client = useQueryClient()
  const [leaving, setLeaving] = useState<ConnectionList['hosts'][number] | null>(null)
  const remove = useMutation({
    mutationFn: (id: string) => call(api.DELETE('/api/v1/connection-hosts/{host_id}', { params: { path: { host_id: id } } })),
    onSuccess: async () => { setLeaving(null); await client.invalidateQueries({ queryKey: ['connections'] }) },
  })
  return (
    <section className="section">
      <header><h2>Approved servers</h2><p className="hint">DataFlowAI connects to these and to nothing else. You approve a server while adding a connection.</p></header>
      <ul className="rows">
        {list.hosts.map((h) => (
          <li key={h.id}>
            <div className="grow"><p className="title">{h.host}, port {h.port}</p><p className="sub">Approved by {h.approved_by}, {ago(h.created_at)}</p></div>
            <button type="button" className="btn small quiet" aria-label={`Withdraw approval of ${h.host}, port ${h.port}`} onClick={() => { remove.reset(); setLeaving(h) }}>Withdraw</button>
          </li>
        ))}
      </ul>
      {leaving && (
        <ConfirmDialog title={`Stop connecting to ${leaving.host}?`} action="Withdraw approval" keep="Keep it approved" error={remove.error} busy={remove.isPending} onConfirm={() => remove.mutate(leaving.id)} onClose={() => setLeaving(null)}>
          Connections to this server stop working at once, until an admin approves it again.
        </ConfirmDialog>
      )}
    </section>
  )
}
