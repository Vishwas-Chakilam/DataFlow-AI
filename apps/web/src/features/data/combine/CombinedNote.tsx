import { useMutation } from '@tanstack/react-query'
import { useState } from 'react'
import { api, call } from '../../../api/client'
import type { CombinedFile, DatasetVersion } from '../../../api/types'
import { useSession } from '../../../app/session'
import { ErrorNote, Note } from '../../../components/ui'
import { canEdit } from '../../../components/words'
import { CombineDialog } from './CombineDialog'
import { StepFacts } from './PreviewFacts'

type Building = { status: 'queued' | 'failed'; name: string | null; error_message: string | null }

export function BuildingNote({ building }: { building: Building }) {
  const name = building.name ?? 'a combined file'
  if (building.status === 'queued') return <p className="hint" role="status">Combining files into “{name}”. It appears here when it is ready.</p>
  return <Note tone="attention" icon="alert">“{name}” was not made. {building.error_message}</Note>
}

/** What a combined file was made from, and an offer to rebuild it when one of those files has a newer version. */
export function CombinedNote({ version, combined, projectId, open }: { version: DatasetVersion; combined: CombinedFile; projectId: string; open: boolean }) {
  const { role } = useSession()
  const [showing, setShowing] = useState(false)
  const rebuild = useMutation({
    mutationFn: () => call(api.POST('/api/v1/dataset-versions/{version_id}/rebuild-preview', { params: { path: { version_id: version.id } } })),
    onSuccess: () => setShowing(true),
  })
  const newer = combined.newest ? combined.sources.filter((s) => s.newer_number !== null) : []
  return <>
    <p className="hint wrap">Combined from {combined.sources.map((s) => `${s.name} version ${s.number}`).join(' and ')}.</p>
    {newer.length > 0 && (
      <Note icon="refresh" action={canEdit(role) && <button type="button" className="btn small" disabled={rebuild.isPending} onClick={() => rebuild.mutate()}>Preview a rebuild</button>}>
        {newer.map((s) => `${s.name} now has version ${s.newer_number}`).join(', and ')}. This file still uses the earlier data.
      </Note>
    )}
    {rebuild.isError && <ErrorNote title="The rebuild could not start." error={rebuild.error} />}
    {open && <div className="dataset-detail"><StepFacts preview={combined.result} /></div>}
    {showing && rebuild.data && <CombineDialog projectId={projectId} files={[]} rebuild={{ job: rebuild.data.id, name: version.dataset_name }} onClose={() => setShowing(false)} />}
  </>
}
