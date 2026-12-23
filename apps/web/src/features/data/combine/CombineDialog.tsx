import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api, call } from '../../../api/client'
import { fieldErrors } from '../../../api/errors'
import { queries } from '../../../api/queries'
import type { DatasetVersion } from '../../../api/types'
import { useSession } from '../../../app/session'
import { Dialog, ErrorNote, Field, Note, Status } from '../../../components/ui'
import { PreviewFacts, SampleRows } from './PreviewFacts'
import { COMPARE, defaultName, emptyDraft, KEEP, MAX_FILES, MAX_KEYS, newStep, removeStep, repeatsRows, setFile, toRecipe, type Compare, type Draft, type DraftStep, type Keep } from './recipe'
import { Suggestions } from './Suggestions'
import './combine.css'

interface Props { projectId: string; files: DatasetVersion[]; onClose: () => void; rebuild?: { job: string; name: string } }

/** Choose, look at what would happen, then make it. A rebuild starts at the second step. */
export function CombineDialog({ projectId, files, onClose, rebuild }: Props) {
  const [draft, setDraft] = useState<Draft>(emptyDraft)
  const [previewId, setPreviewId] = useState<string | null>(rebuild?.job ?? null)
  const ask = useMutation({
    mutationFn: (recipe: Extract<ReturnType<typeof toRecipe>, { recipe: unknown }>['recipe']) =>
      call(api.POST('/api/v1/projects/{project_id}/joins/preview', { params: { path: { project_id: projectId } }, body: { recipe } })),
    onSuccess: (job) => setPreviewId(job.id),
  })
  const ready = toRecipe(draft)
  return (
    <Dialog sheet title={rebuild ? `Rebuild ${rebuild.name}` : 'Combine files'} onClose={onClose}>
      {previewId ? <PreviewStep key={previewId} jobId={previewId} projectId={projectId} rebuild={rebuild?.name} onBack={rebuild ? undefined : () => setPreviewId(null)} onClose={onClose} /> : (
        <div className="stack">
          <p className="lead">Bring columns from several files into one table. Your original files stay as they are.</p>
          <Suggestions projectId={projectId} files={files} onUse={(d) => { setDraft(d); ask.reset() }} />
          <form className="stack" onSubmit={(e) => { e.preventDefault(); if ('recipe' in ready) ask.mutate(ready.recipe) }}>
            <h3>Files to combine</h3>
            <Field label="Start with" hint="The result is about the rows of this file.">
              {(props) => <FileSelect {...props} files={files} value={draft.base} onChange={(id) => setDraft(setFile(draft, 0, id))} />}
            </Field>
            {draft.steps.map((step, i) => (
              <StepForm key={i} index={i} step={step} draft={draft} files={files} onFile={(id) => setDraft(setFile(draft, i + 1, id))}
                onChange={(s) => setDraft({ ...draft, steps: draft.steps.map((old, j) => (j === i ? s : old)) })}
                onRemove={draft.steps.length > 1 ? () => setDraft(removeStep(draft, i)) : undefined} />
            ))}
            {draft.steps.length + 1 < Math.min(MAX_FILES, files.length) && (
              <div><button type="button" className="btn small" onClick={() => setDraft({ ...draft, steps: [...draft.steps, newStep()] })}>Add another file</button></div>
            )}
            {ask.isError && <ErrorNote title="The preview did not start." error={ask.error} />}
            <div className="actions">
              <button type="submit" className="btn primary" disabled={!('recipe' in ready) || ask.isPending}>Preview the result</button>
              <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
            </div>
            {'missing' in ready && <p className="hint">{ready.missing}</p>}
          </form>
        </div>
      )}
    </Dialog>
  )
}

function FileSelect({ files, value, onChange, ...props }: { id: string; files: DatasetVersion[]; value: string; onChange: (id: string) => void }) {
  return (
    <select {...props} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">Choose a file</option>
      {files.map((f) => <option key={f.id} value={f.id}>{f.dataset_name}</option>)}
    </select>
  )
}

function StepForm({ index, step, draft, files, onFile, onChange, onRemove }: {
  index: number; step: DraftStep; draft: Draft; files: DatasetVersion[]; onFile: (id: string) => void; onChange: (step: DraftStep) => void; onRemove?: () => void
}) {
  const file = (id: string) => files.find((f) => f.id === id)
  const earlier = [draft.base, ...draft.steps.slice(0, index).map((s) => s.file)]
  const left = file(earlier[step.to] ?? '')
  const right = file(step.file)
  const setKey = (at: number, side: 'left' | 'right', value: string) => onChange({ ...step, keys: step.keys.map((k, i) => (i === at ? { ...k, [side]: value } : k)) })
  return (
    <fieldset className="cmb-file">
      <legend>File {index + 2}</legend>
      <Field label="Add">{(props) => <FileSelect {...props} files={files} value={step.file} onChange={onFile} />}</Field>
      {index > 0 && (
        <Field label="Match it with">
          {(props) => (
            <select {...props} value={step.to} onChange={(e) => onChange({ ...step, to: Number(e.target.value), keys: step.keys.map((k) => ({ ...k, left: '' })) })}>
              {earlier.map((id, i) => <option key={i} value={i}>{file(id)?.dataset_name ?? `File ${i + 1}`}</option>)}
            </select>
          )}
        </Field>
      )}
      {left && right && <>
        {step.keys.map((key, i) => (
          <div className="cmb-key" key={i}>
            <Field label={i === 0 ? `Column in ${left.dataset_name}` : `And column in ${left.dataset_name}`}>{(props) => <ColumnSelect {...props} file={left} value={key.left} onChange={(v) => setKey(i, 'left', v)} />}</Field>
            <Field label={`holds the same values as, in ${right.dataset_name}`}>{(props) => <ColumnSelect {...props} file={right} value={key.right} onChange={(v) => setKey(i, 'right', v)} />}</Field>
          </div>
        ))}
        <div className="actions">
          {step.keys.length < MAX_KEYS && <button type="button" className="btn small quiet" onClick={() => onChange({ ...step, keys: [...step.keys, { left: '', right: '' }] })}>Match on one more column</button>}
          {step.keys.length > 1 && <button type="button" className="btn small quiet" onClick={() => onChange({ ...step, keys: step.keys.slice(0, -1) })}>Remove the last column</button>}
        </div>
        <Field label="Rows without a match">
          {(props) => <select {...props} value={step.keep} onChange={(e) => onChange({ ...step, keep: e.target.value as Keep })}>{Object.entries(KEEP).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>}
        </Field>
        <Field label="Compare values" hint="Blanks never match, and spaces around a value are ignored.">
          {(props) => <select {...props} value={step.compare} onChange={(e) => onChange({ ...step, compare: e.target.value as Compare })}>{Object.entries(COMPARE).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>}
        </Field>
      </>}
      {onRemove && <div><button type="button" className="btn small quiet" onClick={onRemove}>Remove this file</button></div>}
    </fieldset>
  )
}

function ColumnSelect({ file, value, onChange, ...props }: { id: string; file: DatasetVersion; value: string; onChange: (name: string) => void }) {
  return (
    <select {...props} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">Choose a column</option>
      {file.inspection?.columns.map((c) => <option key={c} value={c}>{c}</option>)}
    </select>
  )
}

function PreviewStep({ jobId, projectId, rebuild, onBack, onClose }: { jobId: string; projectId: string; rebuild?: string; onBack?: () => void; onClose: () => void }) {
  const client = useQueryClient()
  const { can_access_raw: raw } = useSession()
  const job = useQuery(queries.joinJob(jobId))
  const [typed, setTyped] = useState<string | null>(null)
  const [accepted, setAccepted] = useState(false)
  const preview = job.data?.preview
  const name = typed ?? defaultName(preview?.sources.map((s) => s.label) ?? [])
  const create = useMutation({
    mutationFn: () => call(api.POST('/api/v1/joins', { body: { preview_id: jobId, name: rebuild ? null : name, accept_repeats: accepted } })),
    onSuccess: () => client.invalidateQueries({ queryKey: queries.joins(projectId).queryKey }),
  })
  const built = useQuery({ ...queries.joinJob(create.data?.id ?? ''), enabled: create.isSuccess })
  const outcome = built.data?.status
  useEffect(() => {
    if (outcome === 'done' || outcome === 'failed') for (const key of ['datasets', 'joins', 'projects']) void client.invalidateQueries({ queryKey: [key] })
  }, [client, outcome])
  const back = onBack && <button type="button" className="btn quiet" onClick={onBack}>Change the choices</button>

  if (job.isError && !job.data) return <ErrorNote error={job.error} retry={() => void job.refetch()} />
  if (!job.data || job.data.status === 'queued') return <div className="stack" role="status"><Status label={{ word: 'Counting matches', tone: 'active', icon: 'ring' }} /><p className="hint">Every row is checked. Nothing is made yet.</p></div>
  if (job.data.status === 'failed' || !preview) return <div className="stack"><Note tone="attention" icon="alert">{job.data.error_message ?? 'The preview could not be made.'}</Note><div className="actions">{back}</div></div>
  if (create.isSuccess && outcome !== 'failed') {
    return (
      <div className="stack" role="status">
        {outcome === 'done'
          ? <Note tone="good" icon="done">“{rebuild ?? name}” was made with {preview.rows.toLocaleString('en-US')} rows. It is being checked like any other file and will then be ready to use.</Note>
          : <><Status label={{ word: 'Combining the files', tone: 'active', icon: 'ring' }} /><p className="hint">You can close this. The file appears in the list when it is ready.</p></>}
        <div className="actions"><button type="button" className="btn primary" onClick={onClose}>{outcome === 'done' ? 'Done' : 'Close'}</button></div>
      </div>
    )
  }
  const errors = fieldErrors(create.error)
  const repeats = repeatsRows(preview)
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); create.mutate() }}>
      <PreviewFacts preview={preview} />
      {job.data.has_sample && raw && <SampleRows jobId={jobId} />}
      {!preview.refusal && <>
        {rebuild
          ? <p className="hint">This adds a new version. Earlier versions and their runs stay as they are.</p>
          : <Field label="Name of the combined file" error={errors.name}>{(props) => <input {...props} maxLength={200} value={name} onChange={(e) => setTyped(e.target.value)} />}</Field>}
        {repeats && <label className="check-row"><input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} />I understand that some rows are repeated and totals can be counted more than once</label>}
      </>}
      {create.isError && !errors.name && <ErrorNote title="The files were not combined." error={create.error} />}
      {outcome === 'failed' && <Note tone="attention" icon="alert">The files were not combined. {built.data?.error_message}</Note>}
      <div className="actions">
        {!preview.refusal && <button type="submit" className="btn primary" disabled={create.isPending || (repeats && !accepted) || (!rebuild && !name.trim())}>{rebuild ? 'Make the new version' : 'Make the combined file'}</button>}
        {back}
      </div>
    </form>
  )
}
