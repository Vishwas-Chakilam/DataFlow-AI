import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api, call } from '../../api/client'
import { ApiError, fieldErrors } from '../../api/errors'
import { queries, rememberSession } from '../../api/queries'
import type { components } from '../../api/schema'
import { Dialog, ErrorNote, Note } from '../../components/ui'
import { formText, PasswordField } from './PasswordField'

export function ChangePasswordDialog({ onClose }: { onClose: () => void }) {
  const client = useQueryClient()
  const session = queries.session().queryKey
  const change = useMutation({
    meta: { checksPassword: true },
    mutationFn: (body: components['schemas']['PasswordChange']) => call(api.POST('/api/v1/account/password', { body })),
    onSuccess: (renewed) => client.setQueryData(session, rememberSession(renewed)),
    // The same answer means a wrong password or an ended session. Reading the session again tells which.
    onError: (error) => { if (wrongPassword(error)) void client.invalidateQueries({ queryKey: session }) },
  })
  const fields = fieldErrors(change.error)
  const current = wrongPassword(change.error) ? 'This is not your current password. After several wrong tries, this pauses for up to 15 minutes.' : fields.current
  const next = fields.password ?? fields.new
  return (
    <Dialog title="Change password" onClose={onClose}>
      {change.isSuccess ? (
        <>
          <Note tone="good" icon="done">Your password was changed. You were signed out everywhere else.</Note>
          <div className="actions"><button type="button" className="btn primary" onClick={onClose}>Done</button></div>
        </>
      ) : (
        <form className="stack" onSubmit={(e) => {
          e.preventDefault()
          const text = formText(e.currentTarget)
          change.mutate({ current: text('current'), new: text('new') })
        }}>
          {change.isError && !current && !next && <ErrorNote error={change.error} />}
          <PasswordField label="Current password" name="current" error={current} />
          <PasswordField label="New password" name="new" isNew error={next} />
          <div className="actions">
            <button type="submit" className="btn primary" disabled={change.isPending}>Change password</button>
            <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
          </div>
        </form>
      )}
    </Dialog>
  )
}

const wrongPassword = (error: unknown) => error instanceof ApiError && error.status === 401
