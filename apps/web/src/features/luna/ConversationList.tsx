import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { NavLink, useNavigate } from 'react-router'
import { api, call } from '../../api/client'
import { ago } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, ErrorNote, Field, Load } from '../../components/ui'
import { conversationKey, type Conversation } from './conversation'

type Item = Pick<Conversation, 'id' | 'title' | 'updated_at'>

export function ConversationList({ query, current, projectId }: { query: Parameters<typeof Load<Item[]>>[0]['query']; current?: string; projectId: string }) {
  const [changing, setChanging] = useState<{ item: Item; what: 'rename' | 'delete' } | null>(null)
  return (
    <>
      <Load query={query} rows={3}>
        {(items) => items.length === 0 ? <p className="hint">Your conversations will be listed here. Only you can see them.</p> : (
          <ul className="luna-list">
            {items.map((c) => (
              <li key={c.id} className={c.id === current ? 'is-current' : undefined}>
                <NavLink to={`/ask/${c.id}`}><span className="name">{c.title}</span><span className="hint">{ago(c.updated_at)}</span></NavLink>
                <button type="button" className="btn small icon-only quiet" aria-label={`Rename ${c.title}`} title="Rename" onClick={() => setChanging({ item: c, what: 'rename' })}><Icon name="pencil" size={15} /></button>
                <button type="button" className="btn small icon-only quiet" aria-label={`Delete ${c.title}`} title="Delete" onClick={() => setChanging({ item: c, what: 'delete' })}><Icon name="trash" size={15} /></button>
              </li>
            ))}
          </ul>
        )}
      </Load>
      {changing?.what === 'rename' && <Rename item={changing.item} projectId={projectId} onClose={() => setChanging(null)} />}
      {changing?.what === 'delete' && <Delete item={changing.item} projectId={projectId} open={changing.item.id === current} onClose={() => setChanging(null)} />}
    </>
  )
}

function Rename({ item, projectId, onClose }: { item: Item; projectId: string; onClose: () => void }) {
  const client = useQueryClient()
  const [title, setTitle] = useState(item.title)
  const save = useMutation({
    mutationFn: () => call(api.PATCH('/api/v1/conversations/{conversation_id}', { params: { path: { conversation_id: item.id } }, body: { title: title.trim() } })),
    onSuccess: async (next) => {
      client.setQueryData<Conversation>(conversationKey(item.id), (chat) => chat && { ...chat, title: next.title })
      await client.invalidateQueries({ queryKey: ['conversations', projectId] })
      onClose()
    },
  })
  return (
    <Dialog title="Rename this conversation" onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (title.trim()) save.mutate() }}>
        <Field label="Name">{(props) => <input {...props} required maxLength={120} value={title} onChange={(e) => setTitle(e.target.value)} />}</Field>
        {save.isError && <ErrorNote error={save.error} />}
        <div className="actions"><button type="submit" className="btn primary" disabled={!title.trim() || save.isPending}>Save</button><button type="button" className="btn quiet" onClick={onClose}>Cancel</button></div>
      </form>
    </Dialog>
  )
}

function Delete({ item, projectId, open, onClose }: { item: Item; projectId: string; open: boolean; onClose: () => void }) {
  const client = useQueryClient()
  const navigate = useNavigate()
  const remove = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/conversations/{conversation_id}', { params: { path: { conversation_id: item.id } } })),
    onSuccess: async () => {
      if (open) await navigate('/ask', { replace: true })
      client.removeQueries({ queryKey: conversationKey(item.id) })
      await client.invalidateQueries({ queryKey: ['conversations', projectId] })
      onClose()
    },
  })
  return (
    <Dialog title="Delete this conversation?" onClose={onClose}>
      <p>“<span className="wrap">{item.title}</span>” and the tables Luna made in it are deleted for good. Runs and workflows you started from it stay.</p>
      {remove.isError && <ErrorNote error={remove.error} />}
      <div className="actions">
        <button type="button" className="btn danger primary" disabled={remove.isPending} onClick={() => remove.mutate()}>Delete</button>
        <button type="button" className="btn quiet" onClick={onClose}>Keep it</button>
      </div>
    </Dialog>
  )
}
