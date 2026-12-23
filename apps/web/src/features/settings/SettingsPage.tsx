import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import { useSession } from '../../app/session'
import { ago, bytes, percent, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, Empty, ErrorNote, Load, Note, PageHead, Proportion } from '../../components/ui'
import { canAdminister, canEdit } from '../../components/words'
import { MemorySettings } from '../memory/MemorySettings'
import { EntryDialog, type Entry } from './EntryForm'
import { findItems, kindWord, libraryQuery, policyFacts, type LibraryItem } from './library'
import { ModelSettings } from './ModelSettings'
import { RulesDialog } from './RulesDialog'
import './settings.css'

export function SettingsPage() {
  const session = useSession()
  const [editing, setEditing] = useState(false)
  const admin = canAdminister(session.role)
  return (
    <div className="page">
      <title>Settings · DataFlowAI</title>
      <PageHead title="Settings" lead={`Shared files, storage and rules for ${session.tenant_name}.`} />
      {admin && <ModelSettings />}
      <Library />
      <Storage />
      <MemorySettings />
      <section className="section set-section">
        <header>
          <h2>What your organization allows</h2>
          <p className="hint">{admin ? 'You can change these.' : 'Set by your administrator.'} Each run keeps the rules it started with.</p>
          {admin && <button type="button" className="btn small" onClick={() => setEditing(true)}>Change name and rules</button>}
        </header>
        <div className="set-policy">
          {policyFacts(session.policy).map((group) => (
            <div key={group.title}>
              <h3>{group.title}</h3>
              <dl>{group.facts.map(([term, value]) => <div key={term}><dt>{term}</dt><dd>{value}</dd></div>)}</dl>
            </div>
          ))}
        </div>
        {editing && <RulesDialog session={session} onClose={() => setEditing(false)} />}
      </section>
    </div>
  )
}

function Library() {
  const { role } = useSession()
  const editable = canEdit(role)
  const library = useQuery(libraryQuery())
  const [search, setSearch] = useState('')
  const [kind, setKind] = useState('')
  return (
    <section className="section set-section">
      <header><h2>Organization artifacts</h2><p className="hint">Run results kept for everyone to find and reuse.</p></header>
      <Load query={library}>
        {(items) => {
          if (items.length === 0) {
            return (
              <Empty icon="file" title="Nothing saved yet" action={editable && <Link className="btn" to="/runs">Go to runs</Link>}>
                {editable ? 'Open a finished run, go to Results, then Downloads, and choose Save next to a model, cleaned data or report.' : 'Files that analysts save from their runs will appear here.'}
              </Empty>
            )
          }
          const found = findItems(items, search, kind)
          return (
            <>
              <div className="toolbar" role="search">
                <input type="search" aria-label="Search saved files" placeholder="Name, note, project or person" value={search} onChange={(e) => setSearch(e.target.value)} />
                <select aria-label="Type" value={kind} onChange={(e) => setKind(e.target.value)}>
                  <option value="">Any type</option>
                  {[...new Set(items.map((i) => i.artifact.kind))].map((k) => <option key={k} value={k}>{kindWord(k)}</option>)}
                </select>
                <span className="hint" role="status">{plural(found.length, 'file')}</span>
              </div>
              {found.length === 0
                ? <Empty icon="search" title="No saved files match" action={<button type="button" className="btn" onClick={() => { setSearch(''); setKind('') }}>Clear the search and filter</button>} />
                : <ul className="rows set-library">{found.map((item) => <Item key={item.id} item={item} editable={editable} />)}</ul>}
              {items.length === 200 && <p className="hint">Showing the 200 files saved most recently.</p>}
            </>
          )
        }}
      </Load>
    </section>
  )
}

function Item({ item, editable }: { item: LibraryItem; editable: boolean }) {
  const { artifact } = item
  const client = useQueryClient()
  const [dialog, setDialog] = useState<'edit' | 'remove' | null>(null)
  const refresh = () => client.invalidateQueries({ queryKey: libraryQuery().queryKey })
  // The link is signed for this person and expires soon, so it is asked for only when needed.
  const download = useMutation({
    mutationFn: () => call(api.POST('/api/v1/artifacts/{artifact_id}/download', { params: { path: { artifact_id: artifact.id } } })),
    onSuccess: ({ url }) => Object.assign(document.createElement('a'), { href: url, download: artifact.name }).click(),
  })
  const change = useMutation({
    mutationFn: (entry: Entry) => call(api.PUT('/api/v1/library/{item_id}', { params: { path: { item_id: item.id } }, body: entry })),
    onSuccess: async () => { await refresh(); setDialog(null) },
  })
  const remove = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/library/{item_id}', { params: { path: { item_id: item.id } } })),
    onSuccess: async () => { setDialog(null); await refresh() },
  })
  return (
    <li>
      <span className="tile"><Icon name={artifact.kind === 'bundle' ? 'export' : 'file'} /></span>
      <div className="grow">
        <p className="title">{item.name}</p>
        {item.note && <p className="set-note">{item.note}</p>}
        <p className="sub">{kindWord(artifact.kind)}, {bytes(artifact.bytes)}. From <Link className="wrap" to={`/runs/${item.run_id}`}>{item.dataset_name}, version {item.dataset_version}</Link> in <span className="wrap">{item.project_name}</span></p>
        <p className="sub">Saved by {item.saved_by}, {ago(item.saved_at)}</p>
        {!artifact.downloadable && <p className="sub set-withheld"><Icon name="lock" size={14} />{artifact.withheld_reason ?? 'You cannot download this file.'}</p>}
        {download.isError && <ErrorNote error={download.error} />}
      </div>
      {(artifact.downloadable || editable) && <div className="set-actions">
        {artifact.downloadable && <button type="button" className="btn small" aria-label={`Download ${item.name}`} disabled={download.isPending} onClick={() => download.mutate()}><Icon name="download" size={15} />Download</button>}
        {editable && <button type="button" className="btn small quiet" aria-label={`Edit ${item.name}`} onClick={() => { change.reset(); setDialog('edit') }}>Edit</button>}
        {editable && <button type="button" className="btn small icon-only quiet" aria-label={`Remove ${item.name}`} title="Remove" onClick={() => { remove.reset(); setDialog('remove') }}><Icon name="trash" size={16} /></button>}
      </div>}
      {dialog === 'edit' && <EntryDialog title="Edit entry" action="Save changes" initial={item} error={change.error} busy={change.isPending} onSubmit={change.mutate} onClose={() => setDialog(null)} />}
      {dialog === 'remove' && (
        <Dialog title="Remove from the library?" onClose={() => setDialog(null)}>
          <p>“<span className="wrap">{item.name}</span>” will no longer be listed here. The run keeps its file, so you can save it again later.</p>
          {remove.isError && <ErrorNote error={remove.error} />}
          <div className="actions">
            <button type="button" className="btn danger primary" disabled={remove.isPending} onClick={() => remove.mutate()}>Remove</button>
            <button type="button" className="btn quiet" onClick={() => setDialog(null)}>Keep it</button>
          </div>
        </Dialog>
      )}
    </li>
  )
}

function Storage() {
  // The figures come with the session, which is otherwise read rarely.
  const { data } = useQuery({ ...queries.session(), refetchOnMount: 'always' })
  if (!data) return null
  const { used_bytes: used, quota_bytes: quota } = data
  const words = `${bytes(used)} of ${bytes(quota)} used`
  return (
    <section className="section set-section">
      <header><h2>Storage</h2></header>
      <div className="set-storage">
        <p><strong>{words}</strong> <span className="muted">{percent(used, quota)}</span></p>
        <Proportion label={words} total={quota} parts={[{ label: 'Used', value: Math.min(used, quota), tone: 'kept' }, { label: 'Free', value: Math.max(0, quota - used), tone: 'soft' }]} />
        <p className="hint">Datasets and run results count. Files in the library are not stored twice. {plural(data.active_runs, 'run')} active now, of {data.quota_active_runs} allowed at once.</p>
      </div>
      {used > 0.9 * quota && <Note tone="attention" icon="alert">Storage is nearly full. Delete datasets you no longer need before uploading more.</Note>}
    </section>
  )
}
