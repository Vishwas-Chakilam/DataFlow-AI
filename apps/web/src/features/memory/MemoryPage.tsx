import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import type { Memory, Project } from '../../api/types'
import { useCurrentProject, useSession } from '../../app/session'
import { plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, Empty, ErrorNote, Field, Load, Note, PageHead } from '../../components/ui'
import { canAdminister, canBuild, canEdit } from '../../components/words'
import { MemorySheet } from './MemorySheet'
import { fullness, KIND, origin, STORE } from './words'
import './memory.css'

const PAGE = 50
type Kind = Memory['kind']

export function MemoryPage() {
  const project = useCurrentProject()
  const projects = useQuery(queries.projects())
  return (
    <div className="page">
      <title>Memory · DataFlowAI</title>
      {project ? <Memories key={project.id} project={project} />
        : projects.isError && !projects.data ? <ErrorNote error={projects.error} retry={() => void projects.refetch()} />
          : projects.data && <Empty icon="memory" title="Nothing to remember yet" action={<Link className="btn" to="/">Go to your data</Link>}>Create a project first. After its first finished run, Luna saves what is worth knowing next time.</Empty>}
    </div>
  )
}

function Memories({ project }: { project: Project }) {
  const { role } = useSession()
  const settings = useQuery(queries.memorySettings())
  const [q, setQ] = useState('')
  const [kind, setKind] = useState<Kind | ''>('')
  const [dialog, setDialog] = useState<'note' | 'clear' | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const search = useDelayed(q.trim())
  const list = useInfiniteQuery({
    queryKey: ['memories', 'list', project.id, kind],
    queryFn: ({ pageParam }) => call(api.GET('/api/v1/projects/{project_id}/memories', { params: { path: { project_id: project.id }, query: { limit: PAGE, before: pageParam, kind: kind ? [kind] : undefined } } })),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => last.next_before ?? undefined,
  })
  const found = useQuery({ ...queries.memorySearch(project.id, search), enabled: Boolean(search) })
  const total = list.data?.pages[0]?.total ?? 0
  return (
    <>
      <PageHead title="Memory" lead={<>What Luna has learned in <span className="wrap">{project.name}</span>. It looks here before it plans the next run on similar data.</>}>
        {canBuild(role) && total > 0 && <button type="button" className="btn quiet danger" onClick={() => setDialog('clear')}>Delete all</button>}
        {canEdit(role) && <button type="button" className="btn primary" onClick={() => setDialog('note')}><Icon name="plus" size={16} />Add a note</button>}
      </PageHead>
      {settings.data && <State settings={settings.data} admin={canAdminister(role)} />}
      {settings.data && !kind && fullness(total, settings.data) && <Note tone="attention" icon="alert">{fullness(total, settings.data)}</Note>}
      <div className="toolbar" role="search">
        <input type="search" aria-label="Search memories by meaning" placeholder="Such as: late payments" maxLength={300} value={q} onChange={(e) => setQ(e.target.value)} />
        <select aria-label="Kind" value={kind} onChange={(e) => setKind(e.target.value as Kind | '')}>
          <option value="">Any kind</option>
          {Object.entries(KIND).map(([key, { word }]) => <option key={key} value={key}>{word}</option>)}
        </select>
        {!search && list.data && <span className="hint" role="status">{plural(total, 'memory', 'memories')}</span>}
      </div>
      {search ? (
        <Load query={found}>
          {(answer) => {
            const items = answer.items.filter((m) => !kind || m.kind === kind)
            return (
              <>
                <p className="hint" role="status">
                  {plural(items.length, 'match', 'matches')}, closest first. {answer.store_failed ? 'Your memory store did not answer, so the built-in search was used.'
                    : !answer.by_meaning ? 'Only words could be compared just now, not meaning.' : answer.searched_with !== 'builtin' && `Searched with ${STORE[answer.searched_with]}.`}
                </p>
                {items.length === 0 ? <Empty icon="search" title="No memories match" action={<button type="button" className="btn" onClick={() => { setQ(''); setKind('') }}>Clear the search and filter</button>}>Try other words, or fewer.</Empty>
                  : <Rows items={items} onOpen={setOpen} />}
              </>
            )
          }}
        </Load>
      ) : (
        <Load query={list} rows={6}>
          {({ pages }) => total === 0 ? (kind
            ? <Empty icon="search" title="Nothing of this kind" action={<button type="button" className="btn" onClick={() => setKind('')}>Show every kind</button>} />
            : <Empty icon="memory" title="Nothing remembered yet">After every finished run Luna saves how the data is laid out, what you declared, which problems it found, what it chose and how it turned out. It never saves rows, values from your data or anything about a person.</Empty>
          ) : (
            <>
              <Rows items={pages.flatMap((p) => p.items)} onOpen={setOpen} />
              {list.hasNextPage && <div className="actions mem-more"><button type="button" className="btn" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>Show more</button></div>}
              {list.isFetchNextPageError && <ErrorNote error={list.error} />}
            </>
          )}
        </Load>
      )}
      {open && <MemorySheet id={open} onClose={() => setOpen(null)} />}
      {dialog === 'note' && <NoteDialog project={project} topics={settings.data?.topics ?? {}} onClose={() => setDialog(null)} />}
      {dialog === 'clear' && <ClearDialog project={project} onClose={() => setDialog(null)} />}
    </>
  )
}

function useDelayed(value: string): string {
  const [late, setLate] = useState(value)
  useEffect(() => { const timer = setTimeout(() => setLate(value), 350); return () => clearTimeout(timer) }, [value])
  return value && late // clearing the box shows the full list at once
}

function State({ settings: s, admin }: { settings: { enabled: boolean; service_running: boolean; store_failing: boolean; not_yet_removed: number; store_emptying: boolean; store: keyof typeof STORE }; admin: boolean }) {
  const link = admin && <Link className="btn small" to="/settings#memory">Open settings</Link>
  return (
    <div className="mem-state">
      {!s.enabled && <Note tone="attention" action={link}>Memory is turned off for your organization. Luna saves nothing new and uses nothing from here. What is listed stays until someone deletes it.</Note>}
      {s.enabled && !s.service_running && <Note tone="attention" icon="alert">The memory service is not running, or its language model did not load. Runs still work. Until it is back, Luna recognizes only files with exactly the same layout as before, and search compares words, not meaning.</Note>}
      {s.store_failing && <Note tone="attention" icon="alert" action={link}>{STORE[s.store]} does not answer. The built-in search is used until it does.</Note>}
      {s.not_yet_removed > 0 && <Note icon="clock">{plural(s.not_yet_removed, 'deleted memory', 'deleted memories')} not yet removed from the outside store. {s.not_yet_removed === 1 ? 'It' : 'They'} can no longer be found or used here. Luna keeps trying.</Note>}
      {s.store_emptying && <Note icon="clock">The outside store you no longer use is being emptied. The memories themselves are all still here.</Note>}
    </div>
  )
}

const Rows = ({ items, onOpen }: { items: Memory[]; onOpen: (id: string) => void }) => (
  <ul className="rows mem-rows">
    {items.map((m) => (
      <li key={m.id}>
        <span className="tile" title={KIND[m.kind].word}><Icon name={KIND[m.kind].icon} /></span>
        <div className="grow">
          <button type="button" className="mem-open" onClick={() => onOpen(m.id)}>{m.text}</button>
          <p className="sub">{m.topic_label ?? KIND[m.kind].word}. {origin(m)}</p>
        </div>
      </li>
    ))}
  </ul>
)

function NoteDialog({ project, topics, onClose }: { project: Project; topics: Record<string, string>; onClose: () => void }) {
  const client = useQueryClient()
  const [note, setNote] = useState({ topic: 'meaning' as NonNullable<Memory['topic']>, text: '', why: '', dataset_version_id: '' })
  const files = useQuery(queries.datasets(project.id))
  const save = useMutation({
    mutationFn: () => call(api.POST('/api/v1/projects/{project_id}/memories', { params: { path: { project_id: project.id } }, body: { ...note, dataset_version_id: note.dataset_version_id || null } })),
    onSuccess: async () => { onClose(); await client.invalidateQueries({ queryKey: ['memories'] }) },
  })
  const errors = fieldErrors(save.error)
  const ready = Boolean(note.text.trim() && note.why.trim())
  return (
    <Dialog title="Add a note" onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (ready) save.mutate() }}>
        <p className="muted">Notes are found when people search and when Luna answers questions. Write no names, numbers of accounts or values from the data.</p>
        <Field label="What kind of note">
          {(p) => <select {...p} value={note.topic} onChange={(e) => setNote({ ...note, topic: e.target.value as typeof note.topic })}>{Object.entries(topics).map(([key, word]) => <option key={key} value={key}>{word}</option>)}</select>}
        </Field>
        <Field label="Note" error={errors.text}>
          {(p) => <textarea {...p} rows={3} maxLength={300} placeholder="An empty discount means no discount was given." value={note.text} onChange={(e) => setNote({ ...note, text: e.target.value })} />}
        </Field>
        <Field label="Why it matters" error={errors.why}>
          {(p) => <textarea {...p} rows={2} maxLength={300} placeholder="Otherwise the averages come out too high." value={note.why} onChange={(e) => setNote({ ...note, why: e.target.value })} />}
        </Field>
        <Field label="Which file is it about" hint={note.dataset_version_id ? 'The note is deleted together with this file.' : 'Without a file, the note is kept until someone deletes it, also when the project’s files are deleted.'}>
          {(p) => (
            <select {...p} value={note.dataset_version_id} onChange={(e) => setNote({ ...note, dataset_version_id: e.target.value })}>
              <option value="">No single file</option>
              {files.data?.filter((v) => v.status === 'ready').map((v) => <option key={v.id} value={v.id}>{v.dataset_name}, version {v.number}</option>)}
            </select>
          )}
        </Field>
        {files.isError && <ErrorNote error={files.error} retry={() => void files.refetch()} />}
        {save.isError && !errors.text && !errors.why && <ErrorNote error={save.error} />}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!ready || save.isPending}>Save note</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}

function ClearDialog({ project, onClose }: { project: Project; onClose: () => void }) {
  const client = useQueryClient()
  const clear = useMutation({
    mutationFn: () => call(api.POST('/api/v1/projects/{project_id}/memories/clear', { params: { path: { project_id: project.id } } })),
    onSuccess: async () => { onClose(); await Promise.all([['memories'], ['memory-settings']].map((queryKey) => client.invalidateQueries({ queryKey }))) },
  })
  return (
    <Dialog title="Delete all memories of this project?" onClose={onClose}>
      <p>Everything Luna remembers in <strong className="wrap">{project.name}</strong> is deleted, notes included. This cannot be undone. Runs and results stay, and Luna starts learning again with the next run.</p>
      {clear.isError && <ErrorNote error={clear.error} />}
      <div className="actions">
        <button type="button" className="btn danger primary" disabled={clear.isPending} onClick={() => clear.mutate()}>Delete all</button>
        <button type="button" className="btn quiet" onClick={onClose}>Keep them</button>
      </div>
    </Dialog>
  )
}
