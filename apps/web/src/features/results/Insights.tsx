import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { queries } from '../../api/queries'
import type { Run, SegmentsView } from '../../api/types'
import { count, decimal, percent, plural } from '../../components/format'
import { Empty, Note } from '../../components/ui'
import { AddToDashboard } from '../dashboards/AddToDashboard'
import { ChartCard } from './Chart'
import { Decisions, More, Result, Section } from './parts'

export function Insights({ run }: { run: Run }) {
  const insights = useQuery(queries.insights(run.id))
  return (
    <>
      <Result query={insights} run={run} kinds={['explore']}>
        {(view) => (
          <>
            {view.charts.length === 0
              ? <Empty icon="chart" title="Nothing stood out clearly enough to report">Every column was checked. The reasons are below.</Empty>
              : (
                <>
                  <Note>{view.association_note} The findings cover {view.scope.replace(/^All /, 'all ')}.</Note>
                  <div className="chart-grid">{view.charts.map((c) => <ChartCard key={c.id} chart={c}><AddToDashboard chart={c} run={run} /></ChartCard>)}</div>
                </>
              )}
            {(view.skipped?.length ?? 0) > 0 && <More title="What was left out, and why"><Decisions items={view.skipped ?? []} /></More>}
          </>
        )}
      </Result>
      {run.nodes.some((n) => n.kind === 'segment') && <Segments run={run} />}
    </>
  )
}

function Segments({ run }: { run: Run }) {
  const segments = useQuery(queries.segments(run.id))
  return (
    <Section title="Similar groups" hint="Rows that look alike were put together. The groups come from the data, not from a label in your file.">
      <Result query={segments} run={run} kinds={['segment']}>{(view) => (view.eligible ? <Groups view={view} /> : <Note icon="skip">{view.reason}</Note>)}</Result>
    </Section>
  )
}

function Groups({ view }: { view: SegmentsView }) {
  return (
    <>
      <p className="lead">{view.reason}</p>
      <ul className="rows segment-rows">
        {(view.groups ?? []).map((g) => (
          <li key={g.label}>
            <div className="grow"><p className="title">{g.label}</p><p className="sub">{g.highlights.join(' · ')}</p></div>
            <span className="num">{count(g.size)} <span className="muted">{percent(g.share)}</span></span>
          </li>
        ))}
      </ul>
      <p className="hint">
        {plural(view.row_count, 'row')}, grouped by {(view.fields ?? []).join(', ')}.
      </p>
      <details className="hint"><summary>How this was worked out</summary>
        <p>{view.method && `Method: ${view.method}. `}{typeof view.stability === 'number' && `The grouping was repeated on random parts of the rows. Agreement between the repeats: ${decimal(view.stability)}, where 1 is identical.`}</p>
      </details>
    </>
  )
}

/** The first few findings, for the overview. Charts already shown under "What this data is about" are not repeated. */
export function TopFindings({ run }: { run: Run }) {
  const insights = useQuery(queries.insights(run.id))
  const shown = new Set(insights.data?.about?.charts?.map((c) => c.id))
  const top = (insights.data?.charts ?? []).filter((c) => !shown.has(c.id)).slice(0, 2)
  if (top.length === 0) return null
  return (
    <Section title="What the data shows" aside={<Link className="link" to={`/runs/${run.id}/insights`}>See all findings</Link>}>
      <div className="chart-grid">{top.map((c) => <ChartCard key={c.id} chart={c}><AddToDashboard chart={c} run={run} /></ChartCard>)}</div>
    </Section>
  )
}
