import { VIEW_BY_KIND } from '../../api/queries'
import type { NodeState, Run, RunEvent, RunStatus } from '../../api/types'
import { NODE_STATE, RUN_STATUS } from '../../components/words'

/** Apply one event to the run on screen, so progress shows before the next full read. Older events change nothing. */
export function applyEvent(run: Run, event: RunEvent): Run {
  if (event.seq <= run.last_seq) return run
  const { data } = event
  const next = { ...run, last_seq: event.seq }
  if (event.type === 'run.status' && typeof data.status === 'string' && data.status in RUN_STATUS) next.status = data.status as RunStatus
  if (typeof data.node_id !== 'string' || !event.type.startsWith('node.')) return next
  next.nodes = run.nodes.map((node) => {
    if (node.node_id !== data.node_id) return node
    if (event.type === 'node.progress' && typeof data.fraction === 'number') {
      return { ...node, progress: data.fraction, progress_code: typeof data.code === 'string' ? data.code : node.progress_code }
    }
    if (event.type === 'node.state' && typeof data.state === 'string' && data.state in NODE_STATE) {
      const state = data.state as NodeState
      return { ...node, state, attempts: typeof data.attempt === 'number' ? data.attempt : node.attempts,
        started_at: state === 'active' && node.state !== 'active' ? event.created_at : node.started_at }
    }
    return node
  })
  return next
}

/** Which reads an event makes out of date. Progress is already applied, so it needs none. */
export function staleReads(run: Run, event: RunEvent): string[] {
  if (event.type === 'node.progress') return []
  const reads = ['snapshot']
  if (event.type.startsWith('node.')) reads.push('attempts')
  if (event.type === 'node.state' && ['completed', 'waiting', 'failed'].includes(String(event.data.state))) {
    const kind = run.nodes.find((n) => n.node_id === event.data.node_id)?.kind ?? ''
    reads.push('artifacts')
    if (kind in VIEW_BY_KIND) reads.push(VIEW_BY_KIND[kind as keyof typeof VIEW_BY_KIND])
  }
  return reads
}

/** What a screen reader should hear. Starts and progress stay quiet. */
export function announcement(event: RunEvent, titleOf: (nodeId: string) => string): string | null {
  const { data } = event
  if (event.type === 'node.state' && ['completed', 'waiting', 'failed', 'skipped'].includes(String(data.state))) {
    return `${titleOf(String(data.node_id))}: ${NODE_STATE[data.state as NodeState].word.toLowerCase()}`
  }
  if (event.type === 'node.recovered') return `${titleOf(String(data.node_id))} was interrupted and is running again`
  if (event.type === 'run.status' && String(data.status) in RUN_STATUS) return `Run: ${RUN_STATUS[data.status as RunStatus].word.toLowerCase()}`
  if (event.type === 'plan.created' && data.changed === true) return 'Luna changed the plan'
  return null
}

export type Connection = 'connecting' | 'live' | 'reconnecting' | 'polling' | 'ended' | 'signed_out'
export interface Link { connection: Connection; failures: number }
export type LinkEvent = 'open' | 'error' | 'end' | 'signed_out'

const FAILURES_BEFORE_POLLING = 3

/** The stream may drop and return. After repeated failures the page polls, and keeps trying the stream. */
export function nextLink(link: Link, event: LinkEvent): Link {
  if (link.connection === 'ended' || link.connection === 'signed_out') return link
  switch (event) {
    case 'open': return { connection: 'live', failures: 0 }
    case 'end': return { connection: 'ended', failures: 0 }
    case 'signed_out': return { connection: 'signed_out', failures: 0 }
    case 'error': {
      const failures = link.failures + 1
      return { connection: failures >= FAILURES_BEFORE_POLLING ? 'polling' : 'reconnecting', failures }
    }
  }
}
