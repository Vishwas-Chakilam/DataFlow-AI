import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import type { DatasetVersion } from '../../api/types'
import { plural, when } from '../../components/format'
import { Dialog, Digest, ErrorNote, Note, Status } from '../../components/ui'

export function DeleteDialog({ version, onClose }: { version: DatasetVersion; onClose: () => void }) {
  const client = useQueryClient()
  const combined = useQuery(queries.combinedFrom(version.id))
  const others = combined.data ?? []
  const remove = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/dataset-versions/{version_id}', { params: { path: { version_id: version.id }, query: { with_combined: others.length > 0 } } })),
    onSuccess: () => client.invalidateQueries({ queryKey: ['run'] }),
    onError: () => combined.refetch(), // someone may have combined it in the meantime
  })
  // The list is refreshed on closing, so the receipt stays on screen until it has been read.
  const close = () => {
    onClose()
    if (remove.isSuccess) for (const key of ['datasets', 'joins', 'runs', 'projects', 'memories']) void client.invalidateQueries({ queryKey: [key] })
  }
  return (
    <Dialog title={remove.isSuccess ? 'Deletion receipt' : `Delete ${version.dataset_name}?`} onClose={close}>
      {remove.isSuccess ? <DeletionReceipt version={version} /> : <>
        <p>This removes version {version.number} and every file made from it, including cleaned data, reports and models, and what Luna learned from it. Its runs stay in the list without their results. This cannot be undone.</p>
        {others.length > 0 && (
          <Note tone="attention" icon="alert">
            {others.length === 1 ? 'This combined file was made from it and will be deleted too:' : 'These combined files were made from it and will be deleted too:'}
            <ul className="cmb-list">{others.map((o) => <li key={o.dataset_version_id} className="wrap">{o.name}, version {o.number}</li>)}</ul>
          </Note>
        )}
        {combined.isError && <ErrorNote title="Could not check for combined files." error={combined.error} retry={() => void combined.refetch()} />}
        {remove.isError && <ErrorNote error={remove.error} />}
        <div className="actions">
          <button type="button" className="btn danger primary" disabled={remove.isPending || !combined.isSuccess} onClick={() => remove.mutate()}>{others.length > 0 ? `Delete all ${others.length + 1} files` : 'Delete the data'}</button>
          <button type="button" className="btn quiet" onClick={close}>Keep it</button>
        </div>
      </>}
    </Dialog>
  )
}

export function DeletionReceipt({ version }: { version: DatasetVersion }) {
  const deletion = useQuery(queries.deletion(version.id))
  if (deletion.isError && !deletion.data) return <ErrorNote error={deletion.error} retry={() => void deletion.refetch()} />
  const receipt = deletion.data?.receipt
  if (!deletion.data || !receipt) return <Status label={{ word: 'Deleting files', tone: 'active', icon: 'ring' }} />
  const left = Number(receipt.remaining_objects ?? 0)
  return (
    <div className="stack" role="status">
      <Note tone={left === 0 ? 'good' : 'attention'} icon={left === 0 ? 'done' : 'alert'}>
        {left === 0 ? 'All stored files are gone. This was checked after deleting.' : `${plural(left, 'stored file')} could not be removed yet. Deletion will be tried again.`}
      </Note>
      <dl className="facts">
        <dt>File</dt><dd>{version.dataset_name}, version {version.number}</dd>
        <dt>Files deleted</dt><dd>{String(receipt.objects_deleted ?? '–')}</dd>
        <dt>Runs affected</dt><dd>{String(receipt.runs_affected ?? '–')}</dd>
        {receipt.memories_deleted !== undefined && <><dt>Memories deleted</dt><dd>{String(receipt.memories_deleted)}{Number(receipt.memories_to_remove_outside) > 0 && '. Their copies in your outside memory store are being removed; Settings shows when that is done'}{Number(receipt.memories_that_may_remain_outside) > 0 && `. Copies of ${String(receipt.memories_that_may_remain_outside)} may still be in a store that an admin stopped emptying: numbers and random IDs, no text`}</dd></>}
        <dt>SHA-256</dt><dd><Digest value={String(receipt.source_sha256 ?? version.sha256)} /></dd>
        {deletion.data.completed_at && <><dt>Finished</dt><dd>{when(deletion.data.completed_at)}</dd></>}
      </dl>
    </div>
  )
}
