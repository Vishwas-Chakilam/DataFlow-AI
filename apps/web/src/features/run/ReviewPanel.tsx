import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { queries } from '../../api/queries'
import type { Registry, Review, Run } from '../../api/types'
import { useSession } from '../../app/session'
import { when } from '../../components/format'
import { Icon } from '../../components/Icon'
import { ErrorNote } from '../../components/ui'
import { canReview } from '../../components/words'
import { tabFor } from '../results/logic'
import { dependents, reviewWords } from './logic'
import type { SendCommand } from './useCommand'

/** A decision only a person may make. Each button says what it does, and in how many rows. */
export function ReviewPanel({ run, review, registry, titleOf, command }: { run: Run; review: Review; registry: Registry; titleOf: (id: string) => string; command: SendCommand }) {
  const { role } = useSession()
  const node = run.nodes.find((n) => n.node_id === review.node_id)
  const gaps = useQuery({ ...queries.missingness(run.id), enabled: node?.kind === 'missing' })
  if (!node) return null
  const after = dependents(run.plan.graph, node.node_id)
    .filter((id) => run.nodes.some((n) => n.node_id === id && n.state === 'queued')).map(titleOf)
  const words = reviewWords(node, after, gaps.data)
  const sent = review.decided_at !== null || run.commands.some((c) => c.node_id === node.node_id && c.status === 'accepted')
  const evidence = `/runs/${run.id}/${tabFor(node.kind)}`
  return (
    <section className="run-review" aria-labelledby={`review-${review.id}`}>
      <p className="status tone-attention"><Icon name="eye" size={17} />{registry.nodes.find((n) => n.kind === node.kind)?.title ?? titleOf(node.node_id)} needs a decision</p>
      <h2 id={`review-${review.id}`}>{words.question}</h2>
      <ul>
        <li><strong>{words.approve}:</strong> {words.approveEffect}</li>
        <li><strong>{words.reject}:</strong> {words.rejectEffect}</li>
      </ul>
      {sent ? <p className="status tone-active"><Icon name="ring" size={17} />Your organization’s decision was sent. The run is picking it up.</p>
        : canReview(role) ? (
          <div className="actions">
            <button type="button" className="btn primary" disabled={command.isPending} onClick={() => command.send('approve', node.node_id)}>{words.approve}</button>
            <button type="button" className="btn" disabled={command.isPending} onClick={() => command.send('reject', node.node_id)}>{words.reject}</button>
            <Link className="link" to={evidence}>See the evidence first</Link>
          </div>
        ) : <p>A reviewer or admin has to decide. <Link to={evidence}>See the evidence</Link></p>}
      <p className="hint">Without a decision by {when(review.expires_at)}, the run goes on as if the answer was no.</p>
      {command.error && ['approve', 'reject'].includes(command.action ?? '') ? <ErrorNote error={command.error} /> : null}
    </section>
  )
}
