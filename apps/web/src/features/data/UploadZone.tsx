import { useQuery } from '@tanstack/react-query'
import { useId, useState } from 'react'
import { queries } from '../../api/queries'
import type { DatasetVersion } from '../../api/types'
import { bytes, count, percent } from '../../components/format'
import { Icon } from '../../components/Icon'
import { ErrorNote, FieldError } from '../../components/ui'
import { pickerTypes, supportLine } from './file'
import { UPLOAD_STEP, useUpload } from './useUpload'

export function UploadZone({ projectId, onUploaded, compact }: { projectId: string; onUploaded?: (version: DatasetVersion) => void; compact?: boolean }) {
  const id = useId()
  const { data: capabilities } = useQuery(queries.capabilities())
  const [over, setOver] = useState(false)
  const { file, progress, problem, error, choose, cancel, retry } = useUpload(projectId, onUploaded)

  return (
    <div className="stack">
      {progress && file ? <UploadProgress file={file} progress={progress} cancel={cancel} /> : (
        <div className={`drop${over ? ' over' : ''}${compact ? ' compact' : ''}`}
          onDragOver={(e) => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)}
          onDrop={(e) => { e.preventDefault(); setOver(false); choose(e.dataTransfer.files) }}>
          <Icon name="upload" size={compact ? 18 : 22} />
          <p>Drop a file here, or <label htmlFor={id}>choose a file</label></p>
          <input id={id} type="file" className="sr-only" aria-describedby={`${id}-help`}
            accept={capabilities && pickerTypes(capabilities)}
            onChange={(e) => { choose(e.target.files); e.target.value = '' }} />
          <p className="hint" id={`${id}-help`}>{capabilities ? supportLine(capabilities) : 'Loading limits'}</p>
        </div>
      )}
      {problem && <div role="alert"><FieldError>{problem}</FieldError></div>}
      {error !== null && <ErrorNote title="The upload did not finish." error={error} retry={retry} />}
      {capabilities && !compact && (
        <p className="hint">
          Up to {count(capabilities.limits.max_rows)} rows and {count(capabilities.limits.max_columns)} columns, with one table per file. In a workbook, the first visible sheet with a table is used and formulas keep their saved results.
          {' '}Text tables may be compressed (.gz, .zst, .bz2), and a zip may hold one table.
          {' '}Not supported yet: {capabilities.not_supported.map((s, i) => (i === 0 ? s : /^[A-Z][a-z]/.test(s) ? s.charAt(0).toLowerCase() + s.slice(1) : s)).join(', ')}.
        </p>
      )}
    </div>
  )
}

export function UploadProgress({ file, progress, cancel }: { file: File; progress: { step: keyof typeof UPLOAD_STEP; fraction: number }; cancel: () => void }) {
  return (
    <div className="upload-progress">
      <span className="tile"><Icon name="file" /></span>
      <div>
        <p><strong className="wrap">{file.name}</strong> <span className="muted">{bytes(file.size)}</span></p>
        <progress max={1} value={progress.step === 'confirm' ? undefined : progress.fraction} aria-label={UPLOAD_STEP[progress.step]} />
        <p className="hint" role="status">{UPLOAD_STEP[progress.step]}{progress.step === 'send' && <span aria-hidden="true">, {percent(progress.fraction)}</span>}</p>
      </div>
      <button type="button" className="btn small" onClick={cancel}>Cancel</button>
    </div>
  )
}
