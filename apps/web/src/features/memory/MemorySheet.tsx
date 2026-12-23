import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import type { MemoryDetail } from '../../api/types'
import { useSession } from '../../app/session'
import { ago } from '../../components/format'
import { Dialog, ErrorNote, Field, Load, Note } from '../../components/ui'
import { canEdit } from '../../components/words'
import { KIND, origin, usage } from './words'

/** Everything about one memory: what it says, where it was learned, where it was used, and how to correct or delete it. */
export function MemorySheet({ id, onClose }: { id: string; onClose: () => void }) {
  const memory = useQuery(queries.memory(id))
  return <Dialog title={memory.data ? memory.data.topic_label ?? KIND[memory.data.kind].word : 'Memory'} sheet onClose={onClose}><Load query={memory}>{(m) => <Detail key={m.revision} memory={m} onClose={onClose} />}</Load></Dialog>
}

function Detail({ memory: m, onClose }: { memory: MemoryDetail; onClose: () => void }) {
  const { role } = useSession()
  const [mode, setMode] = useState<'read' | 'correct' | 'delete'>('read')
  const note = m.kind === 'note'
  const used = m.used_in.filter((u) => u.used)
  if (mode === 'correct') return <Correct memory={m} onDone={() => setMode('read')} />
  return (
    <div className="stack">
      <p className="mem-text">{m.text}</p>
      {m.was && <p className="hint">Luna had saved: {m.was}</p>}
      <p className="muted">{note ? 'Why it matters: ' : ''}{m.why}</p>
      <p className="hint">{origin(m)}</p>
      {m.learned_from.length > 0 && (
        <section><h3>{note ? 'Which file it is about' : 'Learned from'}</h3>
          <ul className="mem-links">{m.learned_from.map((r) => <li key={`${r.run_id ?? ''}${r.dataset_name}${r.dataset_version}`}>{r.run_id ? <Link className="wrap" to={`/runs/${r.run_id}`}>{r.dataset_name}, version {r.dataset_version}</Link> : <span className="wrap">{r.dataset_name}, version {r.dataset_version}</span>}{r.finished_at && <span className="hint"> {ago(r.finished_at)}</span>}</li>)}</ul>
        </section>
      )}
      {note && <p className="hint">{m.learned_from.length > 0 ? 'Deleted together with this data.' : 'Kept until someone deletes it.'}</p>}
      <section><h3>Where it was used</h3>
        {used.length > 0 && <ul className="mem-links">{used.map((r) => <li key={`${r.run_id}${r.created_at}`}><Link className="wrap" to={`/runs/${r.run_id}`}>{r.dataset_name}</Link> <span className="hint">{ago(r.created_at)}</span></li>)}</ul>}
        <p className="hint">{usage(m)}</p>
      </section>
      {mode === 'delete' ? <Delete memory={m} onKeep={() => setMode('read')} onClose={onClose} /> : canEdit(role) && (
        <div className="actions">
          <button type="button" className="btn" onClick={() => setMode('correct')}>{note ? 'Edit' : 'Correct'}</button>
          <button type="button" className="btn quiet danger" onClick={() => setMode('delete')}>Delete</button>
        </div>
      )}
    </div>
  )
}

function Correct({ memory: m, onDone }: { memory: MemoryDetail; onDone: () => void }) {
  const client = useQueryClient()
  const note = m.kind === 'note'
  const [text, setText] = useState(m.text)
  const [why, setWhy] = useState(m.why)
  const save = useMutation({
    mutationFn: () => call(api.PUT('/api/v1/memories/{memory_id}', { params: { path: { memory_id: m.id } }, body: { text: text.trim(), why: note ? why.trim() : null, expected_revision: m.revision } })),
    onSuccess: async () => { await client.invalidateQueries({ queryKey: ['memories'] }); onDone() },
  })
  const errors = fieldErrors(save.error)
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); if (text.trim()) save.mutate() }}>
      {!note && <Note>Luna worked this out from runs. After a correction, plans no longer use it as a fact.</Note>}
      <Field label={note ? 'Note' : 'What is right'} error={errors.text}>{(p) => <textarea {...p} rows={4} maxLength={300} value={text} onChange={(e) => setText(e.target.value)} />}</Field>
      {note && <Field label="Why it matters" error={errors.why}>{(p) => <textarea {...p} rows={3} maxLength={300} value={why} onChange={(e) => setWhy(e.target.value)} />}</Field>}
      {save.isError && !errors.text && !errors.why && <ErrorNote error={save.error} />}
      <div className="actions">
        <button type="submit" className="btn primary" disabled={!text.trim() || (note && !why.trim()) || save.isPending}>Save</button>
        <button type="button" className="btn quiet" onClick={onDone}>Cancel</button>
      </div>
    </form>
  )
}

function Delete({ memory, onKeep, onClose }: { memory: MemoryDetail; onKeep: () => void; onClose: () => void }) {
  const client = useQueryClient()
  const remove = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/memories/{memory_id}', { params: { path: { memory_id: memory.id } } })),
    onSuccess: async () => {
      onClose()
      client.removeQueries({ queryKey: queries.memory(memory.id).queryKey })
      await Promise.all([['memories'], ['memory-settings']].map((queryKey) => client.invalidateQueries({ queryKey })))
    },
  })
  return (
    <div className="stack" role="group" aria-label="Confirm deletion">
      <p>Delete this memory? {memory.kind !== 'note' && 'Luna may learn it again from a later run.'}</p>
      {remove.isError && <ErrorNote error={remove.error} />}
      <div className="actions">
        <button type="button" className="btn danger primary" autoFocus disabled={remove.isPending} onClick={() => remove.mutate()}>Delete</button>
        <button type="button" className="btn quiet" onClick={onKeep}>Keep it</button>
      </div>
    </div>
  )
}
