import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import type { Artifact } from '../../api/types'
import { useSession } from '../../app/session'
import { Icon } from '../../components/Icon'
import { canEdit } from '../../components/words'
import { EntryDialog, type Entry } from './EntryForm'
import { kindWord, libraryQuery } from './library'

/** Keeps a run's file where the whole organization can find it. `source` names the data it came from, for a clearer default name. */
export function SaveToLibrary({ artifact, source }: { artifact: Artifact; source?: string }) {
  const { role } = useSession()
  const client = useQueryClient()
  const editable = canEdit(role)
  const library = useQuery({ ...libraryQuery(), enabled: editable })
  const [open, setOpen] = useState(false)
  const save = useMutation({
    mutationFn: (entry: Entry) => call(api.POST('/api/v1/library', { body: { artifact_id: artifact.id, ...entry } })),
    onSuccess: () => setOpen(false),
    onSettled: () => client.invalidateQueries({ queryKey: libraryQuery().queryKey }),
  })
  if (!editable) return null
  if (library.data?.some((item) => item.artifact.id === artifact.id)) {
    return <Link className="btn quiet" to="/settings"><Icon name="check" size={16} />In the library</Link>
  }
  const title = kindWord(artifact.kind)
  return (
    <>
      <button type="button" className="btn quiet" aria-label={`Save ${title} for your organization`} onClick={() => { save.reset(); setOpen(true) }}><Icon name="plus" size={16} />Save</button>
      {open && (
        <EntryDialog title="Save for your organization" action="Save" initial={{ name: (source ? `${title}, ${source}` : title).slice(0, 120), note: '' }}
          error={save.error} busy={save.isPending} onSubmit={save.mutate} onClose={() => setOpen(false)}>
          <p className="muted">Everyone in your organization will see this entry in Settings. Downloading still needs the same access as here.</p>
        </EntryDialog>
      )}
    </>
  )
}
