import { useState } from 'react'
import { Link } from 'react-router'
import { newId } from '../../api/client'
import type { CombinedFile, DatasetVersion } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, bytes, plural, when } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Digest, ErrorNote, Note, Status } from '../../components/ui'
import { canEdit, DATASET_STATUS, FILE_FORMAT, LOGICAL_TYPE, SCAN } from '../../components/words'
import { CombinedNote } from './combine/CombinedNote'
import { DeleteDialog } from './DeleteDialog'
import { useStartRun } from './startRun'

const COMPRESSION = { gzip: 'gzip', bzip2: 'bzip2', zstd: 'Zstandard', zip: 'a zip file' }
const DELIMITER: Record<string, string> = { ',': 'Comma', ';': 'Semicolon', '\t': 'Tab', '|': 'Vertical bar' }

export function DatasetRow({ version, projectId, combined }: { version: DatasetVersion; projectId: string; combined?: CombinedFile }) {
  const { role } = useSession()
  const [open, setOpen] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [requestKey] = useState(newId)
  const describe = useStartRun()
  const { inspection, status, scan_verdict: scan } = version
  const facts = [
    FILE_FORMAT[inspection?.format ?? version.file_format], inspection?.sheet && `sheet “${inspection.sheet}”`, bytes(version.bytes),
    inspection?.row_estimate != null && `about ${plural(inspection.row_estimate, 'row')}`, inspection && plural(inspection.columns.length, 'column'), `added ${ago(version.created_at)}`,
  ].filter(Boolean).join(', ')
  return (
    <li className="dataset">
      <div className="dataset-main">
        <span className="tile"><Icon name="table" /></span>
        <div className="grow">
          <h3 className="wrap">{version.dataset_name} <span className="muted">version {version.number}</span></h3>
          <p className="sub">{facts}</p>
          {version.origin && <p className="sub wrap">From {version.origin.table} in {version.origin.connection}, read {when(version.origin.imported_at)}{version.origin.new_rows_only && '. New rows only'}</p>}
          <p className="marks"><Status label={DATASET_STATUS[status]} small />{scan && <Status label={SCAN[scan]} small />}</p>
        </div>
        <div className="actions">
          {canEdit(role) && status === 'ready' && <>
            <button type="button" className="btn small" disabled={describe.isPending} title="Clean, check and chart this file. No setup needed."
              onClick={() => describe.mutate({ dataset_version_id: version.id, request_key: requestKey })}>Describe this data</button>
            <Link className="btn small" to={`/models?dataset=${version.id}`}>Build models</Link>
            <Link className="btn small primary" to={`/projects/${projectId}/new-run?dataset=${version.id}`}>Set up a run</Link>
          </>}
          {inspection && (
            <button type="button" className="btn small quiet icon-only" aria-expanded={open} aria-label={`Details of ${version.dataset_name} version ${version.number}`} onClick={() => setOpen(!open)}>
              <span className={open ? 'flip' : undefined}><Icon name="down" size={16} /></span>
            </button>
          )}
          {canEdit(role) && (status === 'ready' || status === 'rejected') && (
            <button type="button" className="btn small quiet icon-only" aria-label={`Delete ${version.dataset_name} version ${version.number}`} title="Delete" onClick={() => setDeleting(true)}><Icon name="trash" size={16} /></button>
          )}
        </div>
      </div>
      {combined && <CombinedNote version={version} combined={combined} projectId={projectId} open={open} />}
      {status === 'inspecting' && <p className="hint" role="status">Scanning the file and reading its structure. This usually takes a few seconds.</p>}
      {status === 'rejected' && <Note tone="attention" icon="alert">{version.error_message ?? 'This file could not be read.'} {combined ? 'Delete it and combine the files again.' : 'Fix the file and upload it again.'} Nothing was analyzed.</Note>}
      {describe.isError && <ErrorNote title="The run did not start." error={describe.error} />}
      {inspection?.warnings?.map((w) => <Note key={w} tone="attention" icon="alert">{w}</Note>)}
      {open && inspection && (
        <div className="dataset-detail">
          <dl className="facts">
            <dt>Format</dt><dd>{FILE_FORMAT[inspection.format ?? version.file_format]}{inspection.compression && `, unpacked from ${COMPRESSION[inspection.compression]}`}</dd>
            {inspection.sheet && <><dt>Sheet used</dt><dd className="wrap">{inspection.sheet}</dd></>}
            {!!inspection.other_sheets?.length && <><dt>Sheets not used</dt><dd className="wrap">{inspection.other_sheets.join(', ')}</dd></>}
            {inspection.header_row != null && <><dt>Header row</dt><dd>{inspection.header_row}</dd></>}
            {inspection.delimiter && <><dt>Separator</dt><dd>{DELIMITER[inspection.delimiter] ?? inspection.delimiter}</dd></>}
            {inspection.encoding && <><dt>Encoding</dt><dd>{inspection.encoding.toUpperCase()}</dd></>}
            <dt>SHA-256</dt><dd><Digest value={version.sha256} /></dd>
          </dl>
          <p className="hint">Types below are guesses from the first rows. A run measures them on every row.</p>
          <ul className="columns">
            {inspection.columns.map((c) => <li key={c}><span className="wrap">{c}</span><span className="muted">{LOGICAL_TYPE[inspection.guessed_types?.[c] ?? ''] ?? 'Not clear yet'}</span></li>)}
          </ul>
        </div>
      )}
      {deleting && <DeleteDialog version={version} onClose={() => setDeleting(false)} />}
    </li>
  )
}
