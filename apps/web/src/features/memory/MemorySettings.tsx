import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useLocation } from 'react-router'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import type { MemoryStore } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, plural } from '../../components/format'
import { Dialog, ErrorNote, Field, Load, Note, Proportion, Segmented } from '../../components/ui'
import { canAdminister } from '../../components/words'
import { STORE, storeState } from './words'
import './memory.css'

/** Whether Luna remembers, and where memories are searched. Everybody sees it; an admin decides. */
export function MemorySettings() {
  const { role } = useSession()
  const admin = canAdminister(role)
  const client = useQueryClient()
  const settings = useQuery(queries.memorySettings())
  const section = useRef<HTMLElement>(null)
  const { hash } = useLocation()
  const loaded = settings.data !== undefined
  useEffect(() => { if (hash === '#memory' && loaded) section.current?.scrollIntoView() }, [hash, loaded])
  const turn = useMutation({
    mutationFn: (body: { enabled: boolean; expected_revision: number }) => call(api.PUT('/api/v1/memory/settings', { body })),
    onSuccess: (now) => client.setQueryData(queries.memorySettings().queryKey, now),
    onError: () => client.invalidateQueries({ queryKey: queries.memorySettings().queryKey }),
  })
  return (
    <section className="section set-section" id="memory" ref={section}>
      <header><h2>Memory</h2><p className="hint">What Luna keeps from finished runs to plan the next ones better. <Link to="/memory">See what it remembers</Link></p></header>
      <Load query={settings} rows={2}>
        {(s) => (
          <>
            {admin ? (
              <label className="check-row"><input type="checkbox" checked={s.enabled} disabled={turn.isPending} onChange={(e) => turn.mutate({ enabled: e.target.checked, expected_revision: s.revision })} />Luna remembers what it learns, for the whole organization</label>
            ) : <p>Memory is {s.enabled ? 'on' : 'off'}, and searched with: {STORE[s.store]}. <span className="muted">Your admin sets this up.</span></p>}
            {turn.isError && <ErrorNote error={turn.error} />}
            {admin && !s.enabled && <p className="hint">While this is off, nothing new is saved and nothing is used. Memories saved earlier stay until someone deletes them.</p>}
            {admin && <Stores />}
          </>
        )}
      </Load>
    </section>
  )
}

function Stores() {
  const stores = useQuery(queries.memoryStores())
  const client = useQueryClient()
  const [adding, setAdding] = useState(false)
  const settled = stores.data?.map((s) => `${s.id}${s.status}`).join()
  useEffect(() => { if (settled !== undefined) void client.invalidateQueries({ queryKey: queries.memorySettings().queryKey }) }, [client, settled])
  return (
    <div className="mem-stores">
      <h3>Where memories are searched</h3>
      <Load query={stores} rows={2}>
        {(list) => {
          const active = list.some((s) => s.status === 'active')
          return (
            <>
              {!active && <p><strong>{STORE.builtin}</strong> is in use. Everything stays in this installation.</p>}
              {active && <p className="hint">The text of every memory stays here in PostgreSQL. The store below only helps to find the closest ones.</p>}
              {list.map((s) => <StoreCard key={s.id} store={s} />)}
              {!list.some((s) => s.status === 'indexing') && <div className="actions"><button type="button" className="btn" onClick={() => setAdding(true)}>{active ? 'Move to another store' : 'Use Qdrant or Pinecone'}</button></div>}
            </>
          )
        }}
      </Load>
      {adding && <StoreDialog onClose={() => setAdding(false)} />}
    </div>
  )
}

function useStoreAction(run: (id: string) => Promise<MemoryStore[]>, onDone: () => void) {
  const client = useQueryClient()
  return useMutation({ mutationFn: run, onSuccess: (now) => { client.setQueryData(queries.memoryStores().queryKey, now); onDone() } })
}

function StoreCard({ store: s }: { store: MemoryStore }) {
  const [dialog, setDialog] = useState<'key' | 'stop' | 'abandon' | null>(null)
  const close = () => setDialog(null)
  const { word, done, total } = storeState(s)
  const name = STORE[s.kind]
  return (
    <article className="mem-store" aria-label={`${name} at ${s.host}`}>
      <p><strong>{name}</strong> <span className="muted wrap">{s.host}{s.collection && `, collection ${s.collection}`}</span></p>
      <p role="status">{word}</p>
      {done !== undefined && total !== undefined && total > 0 && <>
        <Proportion label={`${done} of ${total} sent`} total={total} parts={[{ label: 'Sent', value: done, tone: 'kept' }, { label: 'Left', value: total - done, tone: 'soft' }]} />
        <p className="hint">{done} of {plural(total, 'memory', 'memories')} sent</p>
      </>}
      {s.last_error && <Note tone="attention" icon="alert">{s.last_error} {s.status === 'active' ? 'The built-in search is used until it answers again.' : 'Luna keeps trying.'}{s.failed_at && <span className="hint"> Last tried {ago(s.failed_at)}.</span>}</Note>}
      <details><summary>What this store receives</summary><p className="hint">{s.statement}</p><p className="hint">Agreed by {s.agreed_by}, {ago(s.agreed_at)}.</p></details>
      <div className="actions">
        {s.status !== 'removing' && <button type="button" className="btn small" onClick={() => setDialog('stop')}>{s.status === 'indexing' ? 'Cancel' : 'Go back to the built-in search'}</button>}
        <button type="button" className="btn small quiet" onClick={() => setDialog('key')}>{s.has_key ? 'Change API key' : 'Add an API key'}</button>
        {s.status === 'removing' && s.last_error && <button type="button" className="btn small quiet danger" onClick={() => setDialog('abandon')}>Stop trying</button>}
      </div>
      {dialog === 'key' && <KeyDialog store={s} onClose={close} />}
      {dialog === 'stop' && <Confirm title={s.status === 'indexing' ? `Stop filling ${name}?` : 'Go back to the built-in search?'} action={s.status === 'indexing' ? 'Stop filling' : 'Go back'} onClose={close}
        run={() => call(api.POST('/api/v1/memory/stores/{store_id}/stop', { params: { path: { store_id: s.id } } }))}>
        <p>{s.status === 'indexing' ? `The search you use now stays. What was already sent to ${name} is deleted there.` : `Search switches to the built-in one right away. Then everything of yours at ${name} is deleted there.`} Your memories stay here.</p></Confirm>}
      {dialog === 'abandon' && <Confirm title={`Stop trying to empty ${name}?`} action="Stop trying" danger onClose={close}
        run={() => call(api.POST('/api/v1/memory/stores/{store_id}/abandon', { params: { path: { store_id: s.id } } }))}>
        <p>What is left at <span className="wrap">{s.host}</span> stays there{s.holds ? `: about ${plural(s.holds, 'entry', 'entries')} of numbers and random IDs` : ''}. The API key is deleted here, so DataFlowAI cannot remove it later. Delete it there yourself if you still can: the {s.kind === 'qdrant' ? 'collection' : 'index'}, if nothing else is kept in it.</p></Confirm>}
    </article>
  )
}

function Confirm({ title, action, danger, run, onClose, children }: { title: string; action: string; danger?: boolean; run: () => Promise<MemoryStore[]>; onClose: () => void; children: ReactNode }) {
  const act = useStoreAction(run, onClose)
  return (
    <Dialog title={title} onClose={onClose}>
      {children}
      {act.isError && <ErrorNote error={act.error} />}
      <div className="actions">
        <button type="button" className={`btn primary${danger ? ' danger' : ''}`} disabled={act.isPending} onClick={() => act.mutate('')}>{action}</button>
        <button type="button" className="btn quiet" onClick={onClose}>Leave it as it is</button>
      </div>
    </Dialog>
  )
}

function KeyDialog({ store, onClose }: { store: MemoryStore; onClose: () => void }) {
  const [key, setKey] = useState('')
  const save = useStoreAction((id) => call(api.PUT('/api/v1/memory/stores/{store_id}/key', { params: { path: { store_id: id } }, body: { api_key: key.trim() } })), onClose)
  return (
    <Dialog title={`API key for ${STORE[store.kind]}`} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (key.trim()) save.mutate(store.id) }}>
        <KeyField value={key} onChange={setKey} error={fieldErrors(save.error).api_key} />
        {save.isError && !fieldErrors(save.error).api_key && <ErrorNote error={save.error} />}
        <div className="actions"><button type="submit" className="btn primary" disabled={!key.trim() || save.isPending}>Save key</button><button type="button" className="btn quiet" onClick={onClose}>Cancel</button></div>
      </form>
    </Dialog>
  )
}

const KeyField = ({ value, onChange, optional, error }: { value: string; onChange: (value: string) => void; optional?: boolean; error?: string }) => (
  <Field label="API key" optional={optional} hint="Stored encrypted. Nobody can read it back here." error={error}>
    {(p) => <input {...p} type="password" autoComplete="off" spellCheck={false} maxLength={2000} value={value} onChange={(e) => onChange(e.target.value)} />}
  </Field>
)

/** Two steps: where the store is, then exactly what it will receive, which the admin has to confirm. */
function StoreDialog({ onClose }: { onClose: () => void }) {
  const [form, setForm] = useState({ kind: 'qdrant' as MemoryStore['kind'], url: '', key: '', collection: 'dataflowai-memory' })
  const [agreed, setAgreed] = useState(false)
  const check = useMutation({ mutationFn: () => call(api.POST('/api/v1/memory/stores/statement', { body: { kind: form.kind, url: form.url.trim() } })) })
  const start = useStoreAction(() => call(api.POST('/api/v1/memory/stores', {
    body: { kind: form.kind, url: form.url.trim(), api_key: form.key.trim() || null, collection: form.collection.trim(), agreed: check.data?.statement ?? '' },
  })), onClose)
  const change = (patch: Partial<typeof form>) => { setForm({ ...form, ...patch }); setAgreed(false); check.reset(); start.reset() }
  const pinecone = form.kind === 'pinecone'
  const errors = { ...fieldErrors(check.error), ...fieldErrors(start.error) }
  const failed = start.error ?? check.error
  const ready = Boolean(form.url.trim() && form.collection.trim() && (!pinecone || form.key.trim()))
  return (
    <Dialog title="Search memories with another store" onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (!check.data) check.mutate(); else if (agreed) start.mutate('') }}>
        <Segmented name="store" legend="Store" value={form.kind} onChange={(kind) => change({ kind })} options={[{ value: 'qdrant', label: 'Qdrant' }, { value: 'pinecone', label: 'Pinecone' }]} />
        <Field label={pinecone ? 'Index host' : 'Server address'} error={errors.url} hint={pinecone ? 'In the Pinecone console, create a dense index with 384 dimensions and the cosine metric, then copy its host.' : 'Your own Qdrant server or Qdrant Cloud, with the port if it is not 6333.'}>
          {(p) => <input {...p} type="text" inputMode="url" autoComplete="off" spellCheck={false} maxLength={300} placeholder={pinecone ? 'https://memory-abc123.svc.pinecone.io' : 'https://qdrant.example.com:6333'} value={form.url} onChange={(e) => change({ url: e.target.value })} />}
        </Field>
        <KeyField value={form.key} optional={!pinecone} error={errors.api_key} onChange={(key) => change({ key })} />
        {!pinecone && <Field label="Collection" hint="Luna creates it if it does not exist." error={errors.collection}>{(p) => <input {...p} maxLength={100} pattern="[A-Za-z0-9_\-]+" spellCheck={false} value={form.collection} onChange={(e) => change({ collection: e.target.value })} />}</Field>}
        {check.data && (
          <div className="stack">
            <div className="mem-statement" role="status"><h3>What will leave this installation</h3><p>{check.data.statement}</p></div>
            {!check.data.encrypted && <Note tone="attention" icon="alert">This address has no encryption (http). It is accepted only for a server on your private network.</Note>}
            <label className="check-row"><input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />I have read this and agree to it for our organization</label>
            <p className="hint">Your agreement is kept in the audit log. The search you use now keeps answering until the new store has everything.</p>
          </div>
        )}
        {failed && Object.keys(errors).length === 0 && <ErrorNote error={failed} />}
        {errors.agreed && <ErrorNote error={start.error} />}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={check.data ? !agreed || start.isPending : !ready || check.isPending}>{check.data ? 'Start filling it' : 'Continue'}</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}
