import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'
import { api, call } from '../../api/client'
import { ApiError, fieldErrors } from '../../api/errors'
import { queries, startSession } from '../../api/queries'
import type { components } from '../../api/schema'
import type { LinkView } from '../../api/types'
import { ErrorNote, Field, Load, Note } from '../../components/ui'
import { ROLE, ROLE_MEANING } from '../../components/words'
import { AuthFrame } from './AuthFrame'
import { formText, PasswordField } from './PasswordField'

const TITLE = { organization: 'Set up your organization', join: 'Join your team', reset: 'Choose a new password' } satisfies Record<LinkView['purpose'], string>
const ACTION = { organization: 'Create organization', join: 'Join', reset: 'Save password' } satisfies Record<LinkView['purpose'], string>

export function JoinPage() {
  const { hash } = useLocation()
  // The router remembers the token, so the address, the history and a shared screen do not have to.
  const token = hash.slice(1)
  useEffect(() => {
    if (window.location.hash) window.history.replaceState(window.history.state, '', window.location.pathname)
  }, [hash])
  return token ? <OneTimeLink key={token} token={token} /> : (
    <Unusable title="This link is not complete">Open the whole link you were given, including everything after the # sign.</Unusable>
  )
}

function Unusable({ title, children }: { title: string; children: string }) {
  return (
    <AuthFrame title={title}>
      <div className="stack">
        <h1>{title}</h1>
        <p className="lead">{children}</p>
        <div className="actions"><Link className="btn" to="/">Go to DataFlowAI</Link></div>
      </div>
    </AuthFrame>
  )
}

const spent = (error: unknown) => error instanceof ApiError && (error.status === 410 || error.status === 422)

function OneTimeLink({ token }: { token: string }) {
  const link = useQuery(queries.link(token))
  if (spent(link.error)) return <Unusable title="This link no longer works">It has been used, replaced or has expired. Ask your administrator for a new one.</Unusable>
  return (
    <AuthFrame title={link.data ? TITLE[link.data.purpose] : 'One-time link'}>
      <Load query={link}>{(view) => <Accept token={token} link={view} />}</Load>
    </AuthFrame>
  )
}

function Accept({ token, link }: { token: string; link: LinkView }) {
  const client = useQueryClient()
  const navigate = useNavigate()
  const { data: signedIn } = useQuery(queries.session())
  const accept = useMutation({
    mutationFn: (body: components['schemas']['LinkAccept']) => call(api.POST('/api/v1/auth/link/accept', { body })),
    onSuccess: (session) => {
      startSession(client, session)
      void client.invalidateQueries({ queryKey: queries.authOptions().queryKey }) // the first account ends setup
      void navigate('/', { replace: true })
    },
  })
  const { purpose, organization, role, email } = link
  const fields = fieldErrors(accept.error)
  const placed = ['organization', 'name', 'email', 'password'].some((name) => fields[name])

  return (
    <div className="stack">
      <h1>{purpose === 'join' && organization ? `Join ${organization}` : TITLE[purpose]}</h1>
      {purpose === 'organization' && <p className="lead">You will be its first admin. You can invite other people afterwards.</p>}
      {purpose === 'join' && role && <p className="lead">Your role will be <strong>{ROLE[role]}</strong>. {ROLE_MEANING[role]}</p>}
      {purpose === 'reset' && <p className="lead">You will be signed out everywhere else.</p>}
      {signedIn && (
        <Note tone="attention" icon="alert">You are signed in as {signedIn.display_name}, {signedIn.tenant_name}. If you continue, this browser switches to the account from this link.</Note>
      )}
      {accept.isError && !placed && <ErrorNote error={accept.error} />}
      <form className="stack" onSubmit={(e) => {
        e.preventDefault()
        const text = formText(e.currentTarget)
        accept.mutate({
          token, password: text('password'), name: text('name').trim(),
          ...(purpose === 'organization' && { organization: text('organization').trim(), email: text('email').trim() }),
        })
      }}>
        {purpose === 'organization' && (
          <Field label="Name of your organization" error={fields.organization}>{(props) => <input {...props} name="organization" autoComplete="organization" required maxLength={120} />}</Field>
        )}
        {purpose !== 'reset' && (
          <Field label="Your name" error={fields.name}>{(props) => <input {...props} name="name" autoComplete="name" required maxLength={120} />}</Field>
        )}
        {/* The email stays in the form when it is already decided, so that a password manager saves the right account. */}
        <Field label="Email" hint={purpose === 'organization' && 'You sign in with it.'} error={fields.email}>
          {(props) => <input {...props} name="email" type="email" autoComplete="username" required maxLength={254} readOnly={Boolean(email)} defaultValue={email ?? ''} />}
        </Field>
        <PasswordField label={purpose === 'reset' ? 'New password' : 'Password'} name="password" isNew error={fields.password} />
        <div className="actions"><button type="submit" className="btn primary" disabled={accept.isPending}>{ACTION[purpose]}</button></div>
      </form>
    </div>
  )
}
