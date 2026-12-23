import { useQuery } from '@tanstack/react-query'
import { useEffect, useId, useRef, useState } from 'react'
import { queries } from '../../api/queries'
import { useSession } from '../../app/session'
import { Icon } from '../../components/Icon'
import { ErrorNote, FieldError } from '../../components/ui'
import { canEdit } from '../../components/words'
import { UploadProgress } from '../data/UploadZone'
import { pickerTypes } from '../data/file'
import type { useUpload } from '../data/useUpload'
import { focusOf, focusValue, type Focus } from './conversation'

const MOST = 8000

export function Composer({ projectId, focus, setFocus, upload, send, stop, answering, disabled, error, clearError }: {
  projectId: string; focus: Focus; setFocus: (focus: Focus) => void; upload: ReturnType<typeof useUpload>
  /** Resolves to true once the question is stored, so that the words can go. */
  send: (text: string) => Promise<boolean>; stop?: () => void; answering: boolean; disabled: boolean; error: unknown; clearError: () => void
}) {
  const id = useId()
  const { role } = useSession()
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const box = useRef<HTMLTextAreaElement>(null)
  const datasets = useQuery(queries.datasets(projectId))
  const runs = useQuery(queries.runs({ project_id: projectId, status: ['completed', 'completed_partial'], limit: 20 }))
  const { data: capabilities } = useQuery(queries.capabilities())
  const files = datasets.data?.filter((d) => d.status === 'ready' || d.id === focus.dataset_version_id) ?? []
  const attached = datasets.data?.find((d) => d.id === focus.dataset_version_id)
  const blocked = disabled || answering || sending || attached?.status === 'inspecting' || attached?.status === 'rejected'

  useEffect(() => {
    const area = box.current
    if (!area) return
    area.style.height = 'auto'
    area.style.height = `${Math.min(area.scrollHeight + 2, 220)}px`
  }, [text])

  const submit = async () => {
    if (blocked || !text.trim()) return
    setSending(true)
    if (await send(text.trim())) setText('')
    setSending(false)
    box.current?.focus()
  }

  const chosen = focusValue(focus)
  const known = files.some((f) => `data:${f.id}` === chosen) || runs.data?.some((r) => `run:${r.id}` === chosen)
  return (
    <form className="luna-composer" onSubmit={(e) => { e.preventDefault(); void submit() }}>
      {upload.progress && upload.file && <UploadProgress file={upload.file} progress={upload.progress} cancel={upload.cancel} />}
      {upload.problem && <div role="alert"><FieldError>{upload.problem}</FieldError></div>}
      {upload.error !== null && <ErrorNote title="The upload did not finish." error={upload.error} retry={upload.retry} />}
      {attached?.status === 'inspecting' && <p className="status tone-active" role="status"><Icon name="ring" size={16} />Checking {attached.dataset_name}. You can ask about it in a moment.</p>}
      {attached?.status === 'rejected' && <FieldError>{attached.dataset_name} was not accepted{attached.error_message ? `. ${attached.error_message}` : '.'}</FieldError>}
      {error ? <ErrorNote error={error} retry={clearError} /> : null}
      <label className="sr-only" htmlFor={id}>Your question</label>
      <textarea id={id} ref={box} rows={1} maxLength={MOST} value={text} disabled={disabled} placeholder="Ask about your data" aria-describedby={`${id}-keys`}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          // While a word is being composed, in Japanese for example, Enter belongs to the keyboard.
          if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void submit() }
        }} />
      <div className="luna-tools">
        {canEdit(role) && (
          <label className={`btn icon-only quiet${upload.progress ? ' is-off' : ''}`} title="Add a file">
            <Icon name="plus" /><span className="sr-only">Add a file</span>
            <input type="file" className="sr-only" disabled={upload.progress !== null} accept={capabilities && pickerTypes(capabilities)} onChange={(e) => { upload.choose(e.target.files); e.target.value = '' }} />
          </label>
        )}
        <label className="sr-only" htmlFor={`${id}-about`}>Ask about</label>
        <select id={`${id}-about`} value={chosen} disabled={disabled} onChange={(e) => setFocus(focusOf(e.target.value))}>
          <option value="">All data in this project</option>
          {chosen && !known && <option value={chosen}>{focus.run_id ? 'The chosen run' : 'The chosen file'}</option>}
          {files.length > 0 && <optgroup label="Files">{files.map((f) => <option key={f.id} value={`data:${f.id}`}>{f.dataset_name}, version {f.number}</option>)}</optgroup>}
          {runs.data && runs.data.length > 0 && <optgroup label="Results">{runs.data.map((r) => <option key={r.id} value={`run:${r.id}`}>Results of {r.dataset_name}, version {r.dataset_version}</option>)}</optgroup>}
        </select>
        <span className="hint luna-keys" id={`${id}-keys`}>Enter sends, Shift and Enter starts a new line.</span>
        {stop
          ? <button type="button" className="btn" onClick={stop}><Icon name="stop" size={16} />Stop</button>
          : <button type="submit" className="btn primary" disabled={blocked || !text.trim()}><Icon name="arrow" size={16} />Ask</button>}
      </div>
    </form>
  )
}
