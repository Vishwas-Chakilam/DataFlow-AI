import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries, rememberSession } from '../../api/queries'
import type { components } from '../../api/schema'
import type { Session } from '../../api/types'
import { Dialog, ErrorNote, Field } from '../../components/ui'
import { draftOf, policyOf, RULES } from './rules'

export function RulesDialog({ session, onClose }: { session: Session; onClose: () => void }) {
  const client = useQueryClient()
  const [name, setName] = useState(session.tenant_name)
  const [draft, setDraft] = useState(() => draftOf(session.policy))
  const save = useMutation({
    mutationFn: (body: components['schemas']['OrganizationChange']) => call(api.PATCH('/api/v1/organization', { body })),
    onSuccess: (renewed) => { client.setQueryData(queries.session().queryKey, rememberSession(renewed)); onClose() },
  })
  const fields = fieldErrors(save.error)
  const placed = fields.name || RULES.some((g) => g.numbers.some((r) => fields[`policy.${r.path}`]))
  const submit = () => {
    const renamed = name.trim() !== session.tenant_name
    const edited = JSON.stringify(draft) !== JSON.stringify(draftOf(session.policy))
    if (!renamed && !edited) onClose()
    else save.mutate({ ...(renamed && { name: name.trim() }), ...(edited && { policy: policyOf(session.policy, draft) }) })
  }
  return (
    <Dialog title="Organization name and rules" onClose={onClose} sheet>
      <form className="stack set-rules" onSubmit={(e) => { e.preventDefault(); if (name.trim()) submit() }}>
        <Field label="Name of the organization" error={fields.name}>
          {(props) => <input {...props} required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />}
        </Field>
        {RULES.map((group) => (
          <fieldset key={group.title}>
            <legend>{group.title}</legend>
            {group.switches.map((r) => (
              <label key={r.path} className="check-row">
                <input type="checkbox" checked={draft.on[r.path]} onChange={(e) => setDraft({ ...draft, on: { ...draft.on, [r.path]: e.target.checked } })} />
                <span>{r.label}{r.hint && <span className="hint"> {r.hint}</span>}</span>
              </label>
            ))}
            {group.numbers.map((r) => (
              <Field key={r.path} label={<>{r.label} <span className="muted">({r.unit})</span></>} error={fields[`policy.${r.path}`]}>
                {(props) => (
                  <input {...props} type="number" inputMode={r.scale ? 'decimal' : 'numeric'} required min={r.min} max={r.max} step={r.scale ? 'any' : 1}
                    value={draft.amounts[r.path]} onChange={(e) => setDraft({ ...draft, amounts: { ...draft.amounts, [r.path]: e.target.value } })} />
                )}
              </Field>
            ))}
          </fieldset>
        ))}
        <p className="hint">New runs follow the new rules. Runs that already started keep theirs.</p>
        {save.isError && !placed && <ErrorNote error={save.error} />}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!name.trim() || save.isPending}>Save changes</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}
