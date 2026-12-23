import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { Icon } from '../../components/Icon'
import { ErrorNote } from '../../components/ui'
import { conversationKey, type Conversation, type Proposal } from './conversation'

const LONG = 6
const PLACE: Record<string, string> = { run: '/runs/', workflow: '/workflows/' }

/** Something Luna suggests. It happens only when the person presses the button, and only as written here. */
export function ProposalCard({ proposal, conversationId }: { proposal: Proposal; conversationId: string }) {
  const client = useQueryClient()
  const [all, setAll] = useState(false)
  const { card, status, result } = proposal
  const keep = (next: Proposal) => client.setQueryData<Conversation>(conversationKey(conversationId), (chat) => chat && {
    ...chat, messages: chat.messages.map((m) => ({ ...m, proposals: m.proposals.map((p) => (p.id === next.id ? next : p)) })),
  })
  const path = { params: { path: { proposal_id: proposal.id } } }
  const confirm = useMutation({
    mutationFn: () => call(api.POST('/api/v1/proposals/{proposal_id}/confirm', { ...path, body: { digest: proposal.digest } })),
    onSuccess: (next) => { keep(next); void client.invalidateQueries({ queryKey: ['runs'] }); void client.invalidateQueries({ queryKey: ['templates'] }) },
  })
  const decline = useMutation({ mutationFn: () => call(api.POST('/api/v1/proposals/{proposal_id}/decline', path)), onSuccess: keep })
  const busy = confirm.isPending || decline.isPending
  const lines = all ? card.lines ?? [] : (card.lines ?? []).slice(0, LONG)
  const hidden = (card.lines ?? []).length - lines.length
  return (
    <section className={`luna-card is-${status}`} aria-label={card.title}>
      <h3>{card.title}</h3>
      {lines.length > 0 && <dl className="facts">{lines.map((l) => <div key={l.label}><dt>{l.label}</dt><dd>{l.value}</dd></div>)}</dl>}
      {hidden > 0 && <button type="button" className="link" onClick={() => setAll(true)}>Show {hidden} more</button>}
      {card.warnings?.map((w) => <p key={w} className="luna-warning"><Icon name="info" size={16} />{w}</p>)}
      {confirm.isError && <ErrorNote error={confirm.error} />}
      {decline.isError && <ErrorNote error={decline.error} />}
      {status === 'open' ? (
        <div className="actions">
          <button type="button" className="btn primary" disabled={busy || hidden > 0} aria-describedby={hidden > 0 ? `${proposal.id}-read` : undefined} onClick={() => confirm.mutate()}>{confirm.isPending ? 'Working' : card.confirm}</button>
          <button type="button" className="btn quiet" disabled={busy} onClick={() => decline.mutate()}>No, thanks</button>
          {hidden > 0 && <span className="hint" id={`${proposal.id}-read`}>Read the whole suggestion first.</span>}
        </div>
      ) : (
        <p role="status" className={`status ${status === 'confirmed' ? 'tone-good' : 'tone-neutral'}`}>
          <Icon name={status === 'confirmed' ? 'done' : status === 'declined' ? 'close' : 'clock'} size={17} />
          {status === 'confirmed' ? 'You confirmed this.' : status === 'declined' ? 'You declined this.' : 'This suggestion is more than a day old. Ask Luna again.'}
          {status === 'confirmed' && result?.id && PLACE[result.kind ?? ''] && <Link to={PLACE[result.kind!] + result.id}>{result.label}</Link>}
        </p>
      )}
    </section>
  )
}
