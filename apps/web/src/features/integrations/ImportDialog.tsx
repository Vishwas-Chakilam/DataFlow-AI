import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import type { CatalogTable, Connection } from '../../api/types'
import { plural } from '../../components/format'
import { Dialog, ErrorNote, Field, Load, Note } from '../../components/ui'
import { allReadable, findTables, freeName, isTabular, KINDS } from './logic'

const MANY = 12
const PAGING = [['none', 'Everything comes in one answer'], ['next_link', 'Each answer links to the next page'], ['page_number', 'Pages are numbered']] as const
const nameOf = (t: CatalogTable) => `${t.schema_name}.${t.table}`

/** Chooses what to bring into a project, and starts the first import. */
export function ImportDialog({ projectId, projectName, connectionId, onClose }: { projectId: string; projectName?: string; connectionId?: string; onClose: () => void }) {
  const connections = useQuery(queries.connections())
  const [chosen, setChosen] = useState(connectionId ?? '')
  return (
    <Dialog sheet title={projectName ? `Import into ${projectName}` : 'Import data'} onClose={onClose}>
      <Load query={connections}>
        {({ connections: all }) => {
          const usable = all.filter((c) => c.check_status === 'ok')
          const connection = usable.find((c) => c.id === chosen) ?? usable[0]
          if (!connection) return <Note>No connection works at the moment. Your admin adds connections and tests them under Integrations.</Note>
          return (
            <div className="in-form">
              <Field label="From">
                {(props) => <select {...props} value={connection.id} onChange={(e) => setChosen(e.target.value)}>{usable.map((c) => <option key={c.id} value={c.id}>{c.name} ({KINDS[c.kind].label})</option>)}</select>}
              </Field>
              <Choice key={connection.id} connection={connection} projectId={projectId} onClose={onClose} />
            </div>
          )
        }}
      </Load>
    </Dialog>
  )
}

function Choice({ connection, projectId, onClose }: { connection: Connection; projectId: string; onClose: () => void }) {
  const client = useQueryClient()
  const tabular = isTabular(connection.kind)
  const tables = useQuery({ ...queries.tables(connection.id), enabled: tabular })
  const sources = useQuery(queries.sources(projectId))
  const [search, setSearch] = useState('')
  const [tableName, setTableName] = useState('')
  const [left, setLeft] = useState<string[]>([]) // columns the person took out
  const [marker, setMarker] = useState('')
  const [startAfter, setStartAfter] = useState('')
  const [path, setPath] = useState('')
  const [recordsAt, setRecordsAt] = useState('')
  const [paging, setPaging] = useState<(typeof PAGING)[number][0]>('none')
  const [pageParam, setPageParam] = useState('page')
  const [name, setName] = useState<string | null>(null)

  const found = findTables(tables.data ?? [], search)
  const table = tables.data?.find((t) => nameOf(t) === tableName)
  const readable = table ? allReadable(table) : []
  const columns = readable.filter((c) => !left.includes(c))
  const markers = table?.columns.filter((c) => c.marks_new_rows && c.readable) ?? []
  const start = (table?.table ?? path.split(/[/?]/).filter(Boolean).at(-1) ?? '').replace(/\.[a-z]+$/i, '')
  const shownName = name ?? (start ? freeName(start, sources.data?.map((s) => s.name) ?? []) : '')

  const create = useMutation({
    mutationFn: () => call(api.POST('/api/v1/projects/{project_id}/sources', {
      params: { path: { project_id: projectId } },
      body: {
        connection_id: connection.id, name: shownName.trim(),
        ...(table
          ? { schema_name: table.schema_name, table_name: table.table, columns: left.length ? columns : [], cursor_column: marker || null, start_after: (marker && startAfter.trim()) || null }
          : { table_name: path.trim() }),
        ...(connection.kind === 'web' && { web: { records_at: recordsAt.trim() || null, paging, page_param: pageParam.trim() || 'page' } }),
      },
    })),
    onSuccess: async () => { onClose(); await client.invalidateQueries({ queryKey: ['sources'] }) },
  })
  const errors = fieldErrors(create.error)
  const ready = shownName.trim() && (tabular ? columns.length > 0 : connection.kind === 's3' || path.trim())

  return (
    <form className="in-form" onSubmit={(e) => { e.preventDefault(); if (ready && !create.isPending) create.mutate() }}>
      {tabular && (
        <Load query={tables}>
          {(all) => all.length === 0 ? <Note tone="attention" icon="alert">The account cannot read any table. Your admin can give it access and test the connection again.</Note> : <>
            {all.length > MANY && <input type="search" aria-label="Find a table" placeholder="Find a table" value={search} onChange={(e) => setSearch(e.target.value)} />}
            <Field label="Table" hint={all.length > MANY ? `${plural(found.length, 'table')} to choose from.` : undefined} error={errors.table_name}>
              {(props) => (
                <select {...props} value={tableName} onChange={(e) => { setTableName(e.target.value); setLeft([]); setMarker(''); setStartAfter('') }}>
                  <option value="">Choose a table</option>
                  {table && !found.includes(table) && <option value={tableName}>{tableName}</option>}
                  {found.map((t) => <option key={nameOf(t)} value={nameOf(t)}>{nameOf(t)}</option>)}
                </select>
              )}
            </Field>
          </>}
        </Load>
      )}
      {table && <>
        <details>
          <summary>{left.length === 0 ? `All ${plural(readable.length, 'column')}` : `${columns.length} of ${plural(readable.length, 'column')}`}</summary>
          <fieldset className="in-columns">
            <legend className="sr-only">Columns to import</legend>
            {readable.map((c) => (
              <label key={c} className="check-row">
                <input type="checkbox" checked={!left.includes(c)} onChange={(e) => setLeft(e.target.checked ? left.filter((o) => o !== c) : [...left, c])} />{c}
              </label>
            ))}
          </fieldset>
        </details>
        {readable.length < table.columns.length && <p className="hint">{plural(table.columns.length - readable.length, 'column')} cannot be imported, because they hold files or other content that is not text, a number or a date.</p>}
        <Field label="Which rows should later imports bring?" error={errors.cursor_column}
          hint={marker ? 'Only rows where this column is higher than last time. Changed or deleted rows are not noticed.' : 'The whole table is read each time, so changes and deletions are included.'}>
          {(props) => (
            <select {...props} value={marker} onChange={(e) => setMarker(e.target.value)}>
              <option value="">All rows, every time</option>
              {markers.length > 0 && <optgroup label="Only new rows, told apart by">{markers.map((c) => <option key={c.name} value={c.name}>{c.name} ({c.type})</option>)}</optgroup>}
            </select>
          )}
        </Field>
        {marker && (
          <Field label="Skip rows up to" optional hint={`A value of ${marker}, such as 1000 or 2026-01-31.`} error={errors.start_after}>
            {(props) => <input {...props} maxLength={40} value={startAfter} onChange={(e) => setStartAfter(e.target.value)} />}
          </Field>
        )}
      </>}
      {connection.kind === 's3' && (
        <Field label="Folder or start of the file name" optional hint="Each import takes the newest data file that starts with this, such as Excel, CSV, JSON or Parquet." error={errors.table_name}>
          {(props) => <input {...props} maxLength={1024} spellCheck={false} autoCapitalize="none" value={path} placeholder="exports/orders-" onChange={(e) => setPath(e.target.value)} />}
        </Field>
      )}
      {connection.kind === 'web' && <>
        <Field label="Path" hint={`Added to ${connection.host}${connection.database === '/' ? '/' : `${connection.database}/`}. A data file, such as Excel, CSV or Parquet, or an address that answers with JSON.`} error={errors.table_name}>
          {(props) => <input {...props} maxLength={1024} spellCheck={false} autoCapitalize="none" value={path} placeholder="orders?status=paid" onChange={(e) => setPath(e.target.value)} />}
        </Field>
        <details>
          <summary>Options for JSON services</summary>
          <Field label="Where the records are" optional hint="Only if the answer holds more than one list, such as data.items." error={errors['web.records_at']}>
            {(props) => <input {...props} maxLength={200} spellCheck={false} autoCapitalize="none" value={recordsAt} onChange={(e) => setRecordsAt(e.target.value)} />}
          </Field>
          <Field label="Pages">
            {(props) => <select {...props} value={paging} onChange={(e) => setPaging(e.target.value as typeof paging)}>{PAGING.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select>}
          </Field>
          {paging === 'page_number' && (
            <Field label="Name of the page number in the address" error={errors['web.page_param']}>
              {(props) => <input {...props} maxLength={40} spellCheck={false} autoCapitalize="none" value={pageParam} onChange={(e) => setPageParam(e.target.value)} />}
            </Field>
          )}
        </details>
      </>}
      <Field label="Name in this project" hint="Every import adds a new version under this name." error={errors.name}>
        {(props) => <input {...props} maxLength={200} value={shownName} onChange={(e) => setName(e.target.value)} />}
      </Field>
      {create.isError && Object.keys(errors).length === 0 && <ErrorNote error={create.error} />}
      <div className="actions">
        <button type="submit" className="btn primary" disabled={!ready || create.isPending}>Import</button>
        <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
      </div>
    </form>
  )
}
