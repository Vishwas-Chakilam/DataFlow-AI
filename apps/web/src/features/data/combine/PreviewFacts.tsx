import { useQuery } from '@tanstack/react-query'
import { queries } from '../../../api/queries'
import type { JoinPreview } from '../../../api/types'
import { count, plural } from '../../../components/format'
import { Note, Skeleton } from '../../../components/ui'
import { COMPARE, EXACT_TERM, keyText, renamed, rowSum, stepSentences } from './recipe'

export function StepFacts({ preview }: { preview: JoinPreview }) {
  const labels = preview.sources.map((s) => s.label)
  return (
    <div className="stack">
      {preview.steps.map((step) => (
        <section key={step.position} className="cmb-step">
          <h3 className="wrap">Adding {labels[step.position]}</h3>
          <p className="hint wrap">Matched with {labels[step.to]} on {keyText(step.keys)}</p>
          <ul className="cmb-list">{stepSentences(step, labels).map((s) => <li key={s} className="wrap">{s}</li>)}</ul>
        </section>
      ))}
      <details>
        <summary>Exact terms and row counts</summary>
        <dl className="facts">
          {preview.sources.map((s) => <div key={s.dataset_version_id} className="cmb-fact"><dt className="wrap">{s.label}</dt><dd>{plural(s.rows_in_file, 'row')} in the file, {count(s.set_aside)} malformed, {count(s.rows)} used</dd></div>)}
          {preview.steps.map((s) => (
            <div key={s.position} className="cmb-fact"><dt className="wrap">{labels[s.position]}</dt><dd className="wrap">{EXACT_TERM[s.keep]} on {keyText(s.keys)}. Values compared: {COMPARE[s.compare].toLowerCase()}. Rows: {rowSum(s)}</dd></div>
          ))}
        </dl>
      </details>
    </div>
  )
}

export function PreviewFacts({ preview }: { preview: JoinPreview }) {
  const labels = preview.sources.map((s) => s.label)
  const changed = renamed(preview)
  return <>
    {preview.refusal
      ? <Note tone="attention" icon="alert"><strong>This cannot be made.</strong> {preview.refusal}</Note>
      : <p className="cmb-total"><strong>{plural(preview.rows, 'row')}</strong> and <strong>{plural(preview.columns.length, 'column')}</strong> in the result</p>}
    {preview.warnings?.map((w) => <Note key={w} tone="attention" icon="alert">{w}</Note>)}
    <StepFacts preview={preview} />
    {changed.length > 0 && (
      <section className="cmb-step">
        <h3>Renamed columns</h3>
        <p className="hint">These names were already used by an earlier file.</p>
        <ul className="cmb-list">{changed.map((c) => <li key={c.name} className="wrap">{c.source_name} in {labels[c.source]} becomes {c.name}</li>)}</ul>
      </section>
    )}
    {preview.left_out.length > 0 && <p className="hint wrap">Not repeated in the result, because they hold the matching values: {preview.left_out.map((c) => `${c.source_name} from ${labels[c.source]}`).join(', ')}.</p>}
  </>
}

export function SampleRows({ jobId }: { jobId: string }) {
  const sample = useQuery(queries.joinSample(jobId))
  if (sample.isPending) return <Skeleton rows={3} />
  if (!sample.data) return <p className="hint">The example rows are no longer available. Preview again to see them.</p>
  const { columns, rows } = sample.data
  return (
    <section className="cmb-step">
      <h3>Example rows</h3>
      <div className="cmb-sample" tabIndex={0} role="region" aria-label="Example rows">
        <table>
          <thead><tr>{columns.map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
          <tbody>{rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={columns[j]}>{cell || <span className="muted">blank</span>}</td>)}</tr>)}</tbody>
        </table>
      </div>
    </section>
  )
}
