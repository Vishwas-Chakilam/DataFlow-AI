import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import { Dialog, ErrorNote, Field } from '../../components/ui'

export function NewProjectDialog({ onClose }: { onClose: () => void }) {
  const client = useQueryClient()
  const navigate = useNavigate()
  const [name, setName] = useState('')
  const create = useMutation({
    mutationFn: () => call(api.POST('/api/v1/projects', { body: { name: name.trim() } })),
    onSuccess: async (project) => {
      onClose()
      await navigate(`/projects/${project.id}`) // first, because the start page moves on by itself once there is a project
      await client.invalidateQueries({ queryKey: queries.projects().queryKey })
    },
  })
  const nameError = fieldErrors(create.error).name
  return (
    <Dialog title="New project" onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate() }}>
        <Field label="Name" error={nameError}>
          {(props) => <input {...props} maxLength={120} value={name} placeholder="Late invoices" onChange={(e) => setName(e.target.value)} />}
        </Field>
        {create.isError && !nameError && <ErrorNote error={create.error} />}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!name.trim() || create.isPending}>Create project</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}
