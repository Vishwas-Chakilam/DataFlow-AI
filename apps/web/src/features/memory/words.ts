import type { Memory, MemoryDetail, MemoryStore } from '../../api/types'
import type { IconName } from '../../components/Icon'
import { ago, plural } from '../../components/format'

export const KIND: Record<Memory['kind'], { word: string; icon: IconName }> = {
  note: { word: 'Notes', icon: 'file' },
  schema: { word: 'Layout of the data', icon: 'table' },
  contract: { word: 'What you declared', icon: 'check' },
  check: { word: 'Problems found', icon: 'alert' },
  review: { word: 'Review decisions', icon: 'eye' },
  plan: { word: 'Stages chosen', icon: 'workflow' },
  outcome: { word: 'Results', icon: 'chart' },
  change: { word: 'Changes since last time', icon: 'refresh' },
}

export const STORE: Record<'builtin' | MemoryStore['kind'], string> = { builtin: 'Built-in search', qdrant: 'Qdrant', pinecone: 'Pinecone' }

/** A warning before old memories are dropped to make room, or nothing while there is plenty. */
export function fullness(inProject: number, s: { project_limit: number; organization_limit: number; organization_total: number }): string | null {
  const near = (count: number, limit: number) => count >= 0.9 * limit
  const where = near(inProject, s.project_limit) ? `This project has ${inProject} of at most ${s.project_limit} memories`
    : near(s.organization_total, s.organization_limit) ? `Your organization has ${s.organization_total.toLocaleString('en-US')} of at most ${s.organization_limit.toLocaleString('en-US')} memories` : null
  return where && `${where}. To make room, the oldest ones are deleted, those that several runs confirmed later. Notes and corrected memories go last. Delete what you no longer need.`
}

/** Where a memory was used, in words. Notes never steer a plan, so nothing is said about plans there. */
export function usage(m: Pick<MemoryDetail, 'kind' | 'was' | 'used_in' | 'conversations'>): string {
  const seen = m.used_in.filter((u) => !u.used).length
  const talks = m.conversations > 0 ? `Luna was given it in ${plural(m.conversations, 'conversation')}.` : ''
  if (m.kind === 'note') return `Notes are not used in plans. Luna finds them when it answers questions. ${talks}`.trim()
  return [
    m.used_in.length === 0 && 'No plan has used it so far.',
    seen > 0 && (seen === m.used_in.length ? `Luna looked at it for ${plural(seen, 'plan')}${m.used_in.length === 20 ? ' lately' : ''} without using it.` : `Luna also looked at it for ${plural(seen, 'other plan')} without using it.`),
    talks, m.was && 'Plans do not use a fact that someone corrected; people and conversations see the corrected text.',
  ].filter(Boolean).join(' ')
}

/** Where a memory comes from, in one line. */
export function origin(memory: Memory): string {
  const seen = ago(memory.last_seen)
  if (memory.kind === 'note') return `${memory.author ? `Written by ${memory.author}` : memory.from_conversation ? 'Noted by Luna in a conversation' : 'Noted by Luna'}, ${seen}`
  return `Learned from ${plural(memory.runs, 'run')}, last ${seen}${memory.author ? `. Corrected by ${memory.author}` : ''}`
}

/** What an outside store is doing now, and how far it is. */
export function storeState(store: MemoryStore): { word: string; done?: number; total?: number } {
  if (store.status === 'indexing') return { word: 'Being filled. The search you have now keeps answering until this is done.', done: store.total - store.to_send, total: store.total }
  if (store.status === 'removing') return { word: 'Being emptied. Everything of yours is deleted there.' }
  const open = [
    store.to_send > 0 && `${plural(store.to_send, 'memory', 'memories')} still to send`,
    store.to_remove > 0 && `${plural(store.to_remove, 'deleted memory', 'deleted memories')} not yet removed there`,
  ].filter(Boolean)
  return { word: `In use${open.length ? `, ${open.join(', ')}` : ' and up to date'}.` }
}
