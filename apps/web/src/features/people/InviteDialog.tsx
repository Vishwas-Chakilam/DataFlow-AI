import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useId, useState } from 'react'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import type { components } from '../../api/schema'
import type { Role } from '../../api/types'
import { when } from '../../components/format'
import { CopyBlock, Dialog, ErrorNote, Field } from '../../components/ui'
import { ROLE, ROLE_MEANING } from '../../components/words'
import { joinLink, USUAL_ACCESS } from './people'

const ROLES = Object.keys(ROLE) as Role[]

export function InviteDialog({ onClose }: { onClose: () => void }) {
  const client = useQueryClient()
  const id = useId()
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<Role>('analyst')
  const [access, setAccess] = useState(USUAL_ACCESS.analyst)
  const invite = useMutation({
    mutationFn: (body: components['schemas']['InvitationCreate']) => call(api.POST('/api/v1/people/invitations', { body })),
    onSuccess: () => void client.invalidateQueries({ queryKey: queries.people().queryKey }),
  })
  if (invite.data) {
    return <LinkDialog key="link" title="Invitation ready" what="join" to={invite.data.email} token={invite.data.token} expires={invite.data.expires_at} onClose={onClose} />
  }
  const fields = fieldErrors(invite.error)
  return (
    <Dialog key="form" title="Invite someone" onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); invite.mutate({ email: email.trim(), role, ...access }) }}>
        <Field label="Email" error={fields.email}>
          {(props) => <input {...props} type="email" autoComplete="off" required maxLength={254} value={email} onChange={(e) => setEmail(e.target.value)} />}
        </Field>
        <fieldset className="ppl-roles">
          <legend className="legend">Role</legend>
          {ROLES.map((r) => (
            <label key={r}>
              <input type="radio" name="role" aria-label={ROLE[r]} aria-describedby={`${id}-${r}`} checked={role === r} onChange={() => { setRole(r); setAccess(USUAL_ACCESS[r]) }} />
              <span><strong>{ROLE[r]}</strong><span className="hint" id={`${id}-${r}`}>{ROLE_MEANING[r]}</span></span>
            </label>
          ))}
        </fieldset>
        <fieldset>
          <legend className="legend">Can also</legend>
          <label className="check-row"><input type="checkbox" checked={access.can_access_raw} onChange={(e) => setAccess({ ...access, can_access_raw: e.target.checked })} />See raw data and download cleaned data</label>
          <label className="check-row"><input type="checkbox" checked={access.can_download_models} onChange={(e) => setAccess({ ...access, can_download_models: e.target.checked })} />Download models</label>
        </fieldset>
        {invite.isError && !fields.email && <ErrorNote error={invite.error} />}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!email.trim() || invite.isPending}>Create invitation link</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}

/** The only time a link is shown: the server keeps no copy that could be read back. */
export function LinkDialog({ title, what, to, token, expires, onClose }: {
  title: string; what: 'join' | 'password'; to: string; token: string; expires: string; onClose: () => void
}) {
  return (
    <Dialog title={title} onClose={onClose}>
      <p>Send this link to <strong className="wrap">{to}</strong> yourself. DataFlowAI does not email it.</p>
      <div className="ppl-link"><CopyBlock label={what === 'join' ? 'Invitation link' : 'Password link'} text={joinLink(window.location.origin, token)} /></div>
      <p className="hint">It works once, until {when(expires)}, for anyone who has it. It is not shown again; if it gets lost, make a new one.</p>
      <div className="actions"><button type="button" className="btn primary" onClick={onClose}>Done</button></div>
    </Dialog>
  )
}
