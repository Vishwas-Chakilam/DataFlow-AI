import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, call } from '../../api/client'
import { queries, startSession } from '../../api/queries'
import type { components } from '../../api/schema'
import { ErrorNote, Field, Load, Note } from '../../components/ui'
import { AuthFrame } from './AuthFrame'
import { formText, PasswordField } from './PasswordField'

export function SignIn() {
  const options = useQuery(queries.authOptions())
  return (
    <AuthFrame title="Sign in">
      <Load query={options}>
        {(auth) => (
          <div className="stack">
            <h1>Sign in</h1>
            {auth.mode === 'local' ? <EmailSignIn needsSetup={auth.needs_setup} /> : (
              <>
                <p className="lead">Your organization manages who can use DataFlowAI. If you are turned away, ask your administrator for access.</p>
                {auth.login_url
                  ? <a className="btn primary" href={`${auth.login_url}?${new URLSearchParams({ return_to: window.location.pathname + window.location.search })}`}>Continue with {auth.label ?? 'your organization'}</a>
                  : <Note tone="attention" icon="alert">Sign-in is not set up yet. Your administrator can finish it.</Note>}
              </>
            )}
          </div>
        )}
      </Load>
    </AuthFrame>
  )
}

function EmailSignIn({ needsSetup }: { needsSetup: boolean }) {
  const client = useQueryClient()
  const signIn = useMutation({
    mutationFn: (body: components['schemas']['SignIn']) => call(api.POST('/api/v1/auth/local', { body })),
    onSuccess: (session) => startSession(client, session),
  })
  return (
    <>
      {needsSetup && (
        <Note>
          <strong>No one has an account here yet.</strong> The person who started DataFlowAI has a setup link: it was printed when they ran <code>python scripts/luna.py up</code>. To print it again, run <code>python scripts/luna.py link</code>.
        </Note>
      )}
      {signIn.isError && <ErrorNote error={signIn.error} />}
      <form className="stack" onSubmit={(e) => {
        e.preventDefault()
        const text = formText(e.currentTarget)
        signIn.mutate({ email: text('email').trim(), password: text('password') })
      }}>
        <Field label="Email">{(props) => <input {...props} name="email" type="email" autoComplete="username" required maxLength={254} />}</Field>
        <PasswordField label="Password" name="password" />
        <div className="actions"><button type="submit" className="btn primary" disabled={signIn.isPending}>{signIn.isPending ? 'Signing in' : 'Sign in'}</button></div>
      </form>
      <p className="hint">Forgot your password? Ask your administrator for a new link.</p>
    </>
  )
}
