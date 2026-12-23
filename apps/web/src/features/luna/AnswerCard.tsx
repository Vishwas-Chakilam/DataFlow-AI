import { count, decimal, plural } from '../../components/format'
import { Table } from '../../components/Table'
import { ChartCard } from '../results/Chart'
import type { AnswerData, AnswerView } from './conversation'

type Cell = AnswerData['rows'][number][number]

function Figures({ data }: { data: AnswerData }) {
  const show = (cell: Cell | undefined, percent: boolean) =>
    cell === null || cell === undefined ? <span className="muted">None</span> : typeof cell === 'number' ? `${decimal(cell)}${percent ? '%' : ''}` : cell
  const lines = data.rows.map((cells, i) => ({ cells, rows: data.counts[i] ?? 0 }))
  return (
    <Table caption={data.described} rows={lines} rowKey={(_, i) => String(i)} empty="No row matched the question."
      columns={[
        ...data.columns.map((c, i) => ({
          key: String(i), label: c.unit && !c.percent ? `${c.label} (${c.unit})` : c.label, numeric: c.kind === 'measure',
          render: (line: (typeof lines)[number]) => show(line.cells[i], c.percent),
          sort: (line: (typeof lines)[number]) => line.cells[i] ?? (c.kind === 'measure' ? -Infinity : ''),
        })),
        { key: 'rows', label: 'Rows behind it', numeric: true, render: (line) => count(line.rows), sort: (line) => line.rows },
      ]} />
  )
}

/** A result Luna worked out: the chart when there is one, and always the figures. */
export function AnswerCard({ answer }: { answer: AnswerView }) {
  const data = answer.result
  if (!data) return <section className="luna-answer" id={`answer-${answer.id}`}><p className="muted">This table shows values from a private column. You no longer have access to those.</p></section>
  return (
    <section className="luna-answer" id={`answer-${answer.id}`} tabIndex={-1} aria-label={data.described}>
      {data.chart ? (
        <>
          <ChartCard chart={data.chart} />
          {data.columns.length > 2 && <details><summary>All figures</summary><Figures data={data} /></details>}
        </>
      ) : (
        <>
          <h3>{data.described}</h3>
          <Figures data={data} />
        </>
      )}
      <p className="hint">
        {data.scope}: {plural(data.matched, 'row')}{data.matched !== data.total && ` of ${count(data.total)}`}.
        {data.hidden_groups > 0 && ` ${plural(data.hidden_groups, 'group')} ${data.hidden_groups === 1 ? 'is' : 'are'} hidden, to protect groups with fewer than ${data.smallest_group} rows.`}
        {data.more_groups > 0 && ` ${plural(data.more_groups, 'more group')} not shown.`}
        {data.notes?.length ? ` ${data.notes.join(' ')}` : ''}
      </p>
    </section>
  )
}
