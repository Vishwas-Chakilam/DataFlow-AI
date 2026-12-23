import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import type { components } from '../../api/schema'
import type { Invitation, Person, Role } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, when } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, Empty, ErrorNote, Load, Note, PageHead } from '../../components/ui'
import { canAdminister, ROLE, ROLE_MEANING } from '../../components/words'
import { InviteDialog, LinkDialog } from './InviteDialog'
import { accessWords } from './people'
import './people.css'

export function PeoplePage() {
  const { role } = useSession()
  return (
    <div className="page">
      <title>People · DataFlowAI</title>
      {canAdminister(role) ? <People /> : <Empty icon="lock" title="Your role cannot manage people">Admins decide who can use DataFlowAI and what they can do.</Empty>}
    </div>
  )
}

function People() {
  const { tenant_name: organization } = useSession()
  const people = useQuery(queries.people())
  const [inviting, setInviting] = useState(false)
  return (
    <>
      <PageHead title="People" lead={`Who can use DataFlowAI in ${organization}, and what they can do.`}>
        {people.data?.managed_here && <button type="button" className="btn primary" onClick={() => setInviting(true)}><Icon name="plus" size={16} />Invite someone</button>}
      </PageHead>
      <Load query={people} rows={5}>
        {(view) => (
          <>
            {!view.managed_here && <Note icon="lock">Your organization’s sign-in service decides who has access and which role they have. Make changes there; they apply the next time a person signs in.</Note>}
            <ul className="rows ppl-list" aria-label="People">
              {view.people.map((p) => <PersonRow key={p.id} person={p} editable={view.managed_here} />)}
            </ul>
            {view.managed_here && (
              <section className="section ppl-invited">
                <header><h2>Pending invitations</h2><p className="hint">{view.invitations.length ? 'People who have a link and have not used it yet.' : 'None right now.'}</p></header>
                {view.invitations.length > 0 && <ul className="rows" aria-label="Pending invitations">{view.invitations.map((i) => <InvitationRow key={i.id} invitation={i} />)}</ul>}
              </section>
            )}
            <details className="section ppl-meaning">
              <summary>What each role can do</summary>
              <dl className="facts">{(Object.keys(ROLE) as Role[]).map((r) => <div key={r}><dt>{ROLE[r]}</dt><dd>{ROLE_MEANING[r]}</dd></div>)}</dl>
            </details>
          </>
        )}
      </Load>
      {inviting && <InviteDialog onClose={() => setInviting(false)} />}
    </>
  )
}

type Change = components['schemas']['PersonChange']

function PersonRow({ person, editable }: { person: Person; editable: boolean }) {
  const session = useSession()
  const client = useQueryClient()
  const isSelf = person.id === session.user_id
  const [asking, setAsking] = useState<Change | null>(null)
  const [link, setLink] = useState<components['schemas']['ResetCreated'] | null>(null)
  const change = useMutation({
    mutationFn: (body: Change) => call(api.PATCH('/api/v1/people/{user_id}', { params: { path: { user_id: person.id } }, body })),
    onSuccess: async () => {
      setAsking(null)
      // A change to one's own access changes what the rest of the page may show.
      await Promise.all([client.invalidateQueries({ queryKey: queries.people().queryKey }), isSelf && client.invalidateQueries({ queryKey: queries.session().queryKey })])
    },
  })
  const reset = useMutation({
    mutationFn: () => call(api.POST('/api/v1/people/{user_id}/reset', { params: { path: { user_id: person.id } } })),
    onSuccess: setLink,
  })
  const ask = (body: Change | null) => { change.reset(); setAsking(body) }
  const shown = change.isPending ? { ...person, ...change.variables } : person
  const name = person.display_name
  const error = change.error ?? reset.error

  return (
    <li className={person.disabled ? 'ppl-off' : undefined}>
      <span className="tile" aria-hidden="true">{name.slice(0, 1).toUpperCase()}</span>
      <div className="grow">
        <p className="title">{name}{isSelf && <span className="muted"> (you)</span>}</p>
        {person.email && <p className="sub wrap">{person.email}</p>}
        <p className="sub">{person.disabled ? 'Turned off. ' : ''}{person.last_sign_in_at ? `Last sign-in ${ago(person.last_sign_in_at)}` : 'Has not signed in yet'}</p>
      </div>
      {editable ? (
        <div className="ppl-controls">
          <select aria-label={`Role of ${name}`} value={shown.role ?? person.role} disabled={change.isPending || person.disabled}
            onChange={(e) => {
              const role = e.target.value as Role
              if (isSelf && person.role === 'admin') ask({ role })
              else change.mutate({ role })
            }}>
            {(Object.keys(ROLE) as Role[]).map((r) => <option key={r} value={r}>{ROLE[r]}</option>)}
          </select>
          <label className="check-row"><input type="checkbox" aria-label={`Raw data for ${name}`} checked={Boolean(shown.can_access_raw)} disabled={change.isPending || person.disabled} onChange={(e) => change.mutate({ can_access_raw: e.target.checked })} />Raw data</label>
          <label className="check-row"><input type="checkbox" aria-label={`Model downloads for ${name}`} checked={Boolean(shown.can_download_models)} disabled={change.isPending || person.disabled} onChange={(e) => change.mutate({ can_download_models: e.target.checked })} />Model downloads</label>
          <div className="ppl-actions">
            {person.disabled
              ? <button type="button" className="btn small" aria-label={`Turn on ${name}`} disabled={change.isPending} onClick={() => change.mutate({ disabled: false })}>Turn on</button>
              : (
                <>
                  {!isSelf && <button type="button" className="btn small" aria-label={`New password link for ${name}`} disabled={reset.isPending} onClick={() => reset.mutate()}>New password link</button>}
                  <button type="button" className="btn small quiet" aria-label={`Turn off ${name}`} disabled={change.isPending} onClick={() => ask({ disabled: true })}>Turn off</button>
                </>
              )}
          </div>
        </div>
      ) : <div className="ppl-fixed"><strong>{ROLE[person.role]}</strong><span className="hint">{accessWords(person)}</span></div>}
      {Boolean(error) && !asking && <div className="ppl-error"><ErrorNote error={error} /></div>}
      {asking && (
        <Dialog title={asking.disabled ? `Turn off ${isSelf ? 'your own account' : name}?` : 'Give up your admin role?'} onClose={() => ask(null)}>
          <p>{asking.disabled
            ? isSelf
              ? 'You will be signed out right away. Another admin has to turn your account on again.'
              : 'They are signed out right away and cannot sign in. Their files, runs and workflows stay, and you can turn the account on again.'
            : `You will be ${ROLE[asking.role ?? 'viewer'].toLowerCase()} and can no longer open this page. Another admin has to change it back.`}</p>
          {change.isError && <ErrorNote error={change.error} />}
          <div className="actions">
            <button type="button" className="btn danger primary" disabled={change.isPending} onClick={() => change.mutate(asking)}>{asking.disabled ? 'Turn off' : 'Give up admin'}</button>
            <button type="button" className="btn quiet" onClick={() => ask(null)}>Cancel</button>
          </div>
        </Dialog>
      )}
      {link && <LinkDialog title="New password link" what="password" to={person.email ?? name} token={link.token} expires={link.expires_at} onClose={() => setLink(null)} />}
    </li>
  )
}

function InvitationRow({ invitation }: { invitation: Invitation }) {
  const client = useQueryClient()
  const withdraw = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/people/invitations/{invitation_id}', { params: { path: { invitation_id: invitation.id } } })),
    onSettled: () => client.invalidateQueries({ queryKey: queries.people().queryKey }),
  })
  return (
    <li>
      <span className="tile"><Icon name="clock" /></span>
      <div className="grow">
        <p className="title">{invitation.email}</p>
        <p className="sub">{ROLE[invitation.role]}. {accessWords(invitation)}</p>
        <p className="sub">Invited by {invitation.invited_by}. Link works until {when(invitation.expires_at)}</p>
        {withdraw.isError && <ErrorNote error={withdraw.error} />}
      </div>
      <button type="button" className="btn small quiet" aria-label={`Withdraw the invitation for ${invitation.email}`} disabled={withdraw.isPending} onClick={() => withdraw.mutate()}>Withdraw</button>
    </li>
  )
}
