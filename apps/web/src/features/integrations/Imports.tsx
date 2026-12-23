import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import type { ImportSource } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, count, plural, when } from '../../components/format'
import { Icon } from '../../components/Icon'
import { ErrorNote, Load, Status } from '../../components/ui'
import { canConfigure } from '../../components/words'
import { ImportDialog } from './ImportDialog'
import { IMPORT } from './logic'
import { ConfirmDialog, HistoryDialog } from './parts'
import './integrations.css'

const UNDER_WAY = ['queued', 'running']

/** Tables and files that this project brings in from connections. */
export function Imports({ projectId }: { projectId: string }) {
  const { role } = useSession()
  const client = useQueryClient()
  const sources = useQuery(queries.sources(projectId))
  const connections = useQuery(queries.connections())
  const [adding, setAdding] = useState(false)
  // A finished import has added a file, so the list above is read again.
  const added = sources.data?.map((s) => s.last_import?.dataset_version_id ?? '').join()
  const seen = useRef(added)
  useEffect(() => {
    if (seen.current !== undefined && seen.current !== added) void client.invalidateQueries({ queryKey: ['datasets', projectId] })
    seen.current = added
  }, [added, client, projectId])

  const usable = connections.data?.enabled && connections.data.connections.length > 0
  if (sources.data?.length === 0 && !usable) {
    return (
      <p className="hint section">
        {canConfigure(role) ? <><Link to="/integrations">Add a connection</Link> to bring in tables from a database, a bucket or a web address.</> : 'Data can also come from a database, a bucket or a web address. Your admin adds connections.'}
      </p>
    )
  }
  return (
    <section className="section">
      <header><h2>Imports</h2>{usable && <button type="button" className="btn small" onClick={() => setAdding(true)}><Icon name="plus" size={15} />Import data</button>}</header>
      <Load query={sources} rows={2}>
        {(list) => list.length === 0
          ? <p className="muted">Nothing is imported into this project yet.</p>
          : <ul className="rows in-rows">{list.map((s) => <Row key={s.id} source={s} on={Boolean(connections.data?.enabled)} />)}</ul>}
      </Load>
      {adding && <ImportDialog projectId={projectId} onClose={() => setAdding(false)} />}
    </section>
  )
}

function Row({ source: s, on }: { source: ImportSource; on: boolean }) {
  const client = useQueryClient()
  const [dialog, setDialog] = useState<'history' | 'remove' | null>(null)
  const params = { path: { source_id: s.id } }
  const refresh = () => client.invalidateQueries({ queryKey: ['sources'] })
  const start = useMutation({ mutationFn: () => call(api.POST('/api/v1/sources/{source_id}/imports', { params })), onSuccess: refresh })
  const remove = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/sources/{source_id}', { params })),
    onSuccess: async () => { setDialog(null); await Promise.all([refresh(), client.invalidateQueries({ queryKey: ['triggers'] })]) },
  })
  const last = s.last_import
  const place = [s.schema_name, s.table_name].filter(Boolean).join('.') || 'the newest file'
  return (
    <li>
      <span className="tile"><Icon name="plug" /></span>
      <div className="grow">
        <p className="title">{s.name}</p>
        <p className="sub">{place} from {s.connection_name}. {s.cursor_column ? `New rows only, by ${s.cursor_column}` : 'Everything, each time'}</p>
        {last && <p className="sub" role="status"><Status label={IMPORT[last.status]} small /> {last.row_count !== null && last.status === 'imported' && `${plural(last.row_count, 'row')}, `}{ago(last.finished_at ?? last.created_at)}</p>}
        {last?.error_message && <p className="sub in-problem">{last.error_message}</p>}
        {start.isError && <ErrorNote error={start.error} />}
      </div>
      <div className="in-actions">
        {on && <button type="button" className="btn small" aria-label={`Import ${s.name} now`} disabled={start.isPending || (last !== null && UNDER_WAY.includes(last.status))} onClick={() => start.mutate()}>Import now</button>}
        <button type="button" className="btn small quiet" aria-label={`History of ${s.name}`} onClick={() => setDialog('history')}>History</button>
        <button type="button" className="btn small quiet icon-only" aria-label={`Delete the import ${s.name}`} title="Delete" onClick={() => { remove.reset(); setDialog('remove') }}><Icon name="trash" size={16} /></button>
      </div>
      {dialog === 'history' && (
        <HistoryDialog title={`Imports of ${s.name}`} name={['imports', s.id]} empty="No imports yet." onClose={() => setDialog(null)}
          load={(query) => call(api.GET('/api/v1/sources/{source_id}/imports', { params: { ...params, query } }))}
          row={(i) => (
            <div className="grow">
              <Status label={IMPORT[i.status]} small />
              <p className="sub">{when(i.created_at)}{i.row_count !== null && i.status === 'imported' && `, ${count(i.row_count)} rows`}</p>
              {i.error_message && <p className="sub">{i.error_message}</p>}
            </div>
          )} />
      )}
      {dialog === 'remove' && (
        <ConfirmDialog title={`Stop importing ${s.name}?`} action="Delete the import" error={remove.error} busy={remove.isPending} onConfirm={() => remove.mutate()} onClose={() => setDialog(null)}>
          Files already imported stay. Automatic runs that use this import pause.
        </ConfirmDialog>
      )}
    </li>
  )
}
