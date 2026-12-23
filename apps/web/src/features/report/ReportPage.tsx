import { useQuery } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { Link, useParams } from 'react-router'
import { queries } from '../../api/queries'
import type { AboutView, ChartSpec, InsightsView, MissingnessView, Run, SummaryView } from '../../api/types'
import { calendarDay, count, percent, plural, when } from '../../components/format'
import { Icon } from '../../components/Icon'
import type { TermName } from '../../components/glossary'
import { Glossary } from '../../components/Term'
import { Empty, ErrorNote, Load, Skeleton } from '../../components/ui'
import { TileCard } from '../dashboards/DashboardPage'
import '../dashboards/dashboards.css'
import { AboutAmounts, AboutFacts, USE } from '../results/About'
import { ChartCard } from '../results/Chart'
import { summaryRows, unusable } from '../results/logic'
import { RowParts } from '../results/parts'
import '../results/results.css'
import './report.css'

function Report({ title, facts, back, children }: { title: string; facts: ReactNode; back: string; children: ReactNode }) {
  const [now] = useState(() => new Date().toISOString())
  return (
    <div className="page report results">
      <title>{`Report on ${title} · DataFlowAI`}</title>
      <div className="report-bar actions">
        <button type="button" className="btn primary" onClick={() => window.print()}><Icon name="print" size={16} />Print or save as PDF</button>
        <Link className="btn quiet" to={back}>Back</Link>
      </div>
      <header className="report-head">
        <h1>{title}</h1>
        <p className="muted">{facts}</p>
        <p className="muted">Report made on {when(now)} with DataFlowAI.</p>
      </header>
      {children}
    </div>
  )
}

const Part = ({ title, children, appendix }: { title: string; children: ReactNode; appendix?: boolean }) => (
  <section className={appendix ? 'section report-appendix' : 'section'}><header><h2>{title}</h2></header>{children}</section>
)

const Methods = ({ charts }: { charts: ChartSpec[] }) => (
  <ol className="report-methods">
    {charts.map((c) => <li key={c.id}><strong>{c.title}</strong><p>{c.method ?? 'No method was recorded.'} Columns: {c.source_columns.join(', ')}. {count(c.denominator)} {c.denominator_label}.</p></li>)}
  </ol>
)

const WORDS: TermName[] = ['typical', 'usual range', 'unusual', 'linked', 'hidden']

/* --- one run ---------------------------------------------------------------------------------- */

export function RunReport() {
  const { runId = '' } = useParams()
  const run = useQuery(queries.run(runId))
  const insights = useQuery(queries.insights(runId))
  const summary = useQuery(queries.summary(runId))
  const missing = useQuery(queries.missingness(runId))
  const failed = [run, insights, summary, missing].find((q) => q.isError)
  if (failed) return <div className="page"><ErrorNote error={failed.error} retry={() => void failed.refetch()} /></div>
  // The whole report waits for every part, so nobody prints half of one.
  if (!run.data || insights.data === undefined || summary.data === undefined || missing.data === undefined) return <div className="page"><Skeleton /></div>
  if (!summary.data && !insights.data) {
    return <div className="page"><Empty icon="file" title="There is nothing to report yet" action={<Link className="btn primary" to={`/runs/${runId}`}>Go to the run</Link>}>A report needs a finished run whose data has not been deleted.</Empty></div>
  }
  return <RunBody run={run.data} insights={insights.data} summary={summary.data} missing={missing.data} />
}

function RunBody({ run, insights, summary, missing }: { run: Run; insights: InsightsView | null; summary: SummaryView | null; missing: MissingnessView | null }) {
  const about = insights?.about
  const charts = insights?.charts ?? []
  const skipped = insights?.skipped ?? []
  return (
    <Report title={run.dataset_name} back={`/runs/${run.id}`} facts={`Version ${run.dataset_version}, analyzed ${when(run.finished_at ?? run.created_at)}.`}>
      <Part title="Summary">
        <div className="stack">
          {run.status === 'completed_partial' && <p>Some stages did not finish, so this report covers only what did.</p>}
          {about && <AboutFacts about={about} />}
          {about && <AboutAmounts about={about} />}
          {charts.length > 0 && <><h3>Main findings</h3><ul className="report-list">{charts.slice(0, 5).map((c) => <li key={c.id}>{c.title}.</li>)}</ul></>}
          {summary && summary.model_outcome !== 'not_requested' && <><h3>Prediction</h3><p>{summary.model_reason}</p></>}
        </div>
      </Part>
      {charts.length > 0 && <Part title="Findings"><div className="report-charts">{charts.map((c) => <ChartCard key={c.id} chart={c} printed />)}</div></Part>}
      <Part title="Can the data be trusted?">
        <div className="stack">
          {summary && <RowParts rows={summaryRows(summary)} total={summary.source_rows} label="Rows in the file" />}
          {missing && <Gaps view={missing} />}
        </div>
      </Part>
      <Part title="Appendix: how this was worked out" appendix>
        <div className="stack">
          <p>Every figure comes from the cleaned copy of the file by fixed calculations. {insights?.association_note}</p>
          {charts.length > 0 && <><h3>Findings, in order</h3><Methods charts={charts} /></>}
          {about && <Meanings about={about} />}
          {skipped.length > 0 && <><h3>Left out on purpose</h3><ul className="report-list">{skipped.map((d, i) => <li key={i}>{d.reason} <span className="muted">({d.rule_id})</span></li>)}</ul></>}
          <h3>Words used</h3><Glossary names={[...WORDS, 'repeats', 'held back']} />
          <p className="hint wrap">Run {run.id}</p>
        </div>
      </Part>
    </Report>
  )
}

function Gaps({ view }: { view: MissingnessView }) {
  const gaps = view.columns.filter((c) => unusable(c) > 0).toSorted((a, b) => unusable(b) / (b.denominator || 1) - unusable(a) / (a.denominator || 1))
  if (gaps.length === 0) return <p>Every value is present in all {plural(view.columns.length, 'column')}.</p>
  return (
    <>
      <h3>Columns with the most gaps</h3>
      <ul className="report-list">{gaps.slice(0, 8).map((c) => <li key={c.column}>{c.column}: {percent(unusable(c), c.denominator)} empty or unreadable. {c.treatment}</li>)}</ul>
      {gaps.length > 8 && <p className="hint">{plural(gaps.length - 8, 'more column')} with smaller gaps.</p>}
    </>
  )
}

const Meanings = ({ about }: { about: AboutView }) => (
  <>
    <h3>What each column was taken to mean</h3>
    <ul className="report-list">{(about.meanings ?? []).map((m) => <li key={m.column}>{m.label} <span className="muted">({m.column})</span>: {USE[m.use].toLowerCase()}{m.unit && `, in ${m.unit}`}{m.guessed && ', a guess from the name'}.</li>)}</ul>
  </>
)

/* --- a dashboard ------------------------------------------------------------------------------ */

export function DashboardReport() {
  const { dashboardId = '' } = useParams()
  const board = useQuery(queries.dashboard(dashboardId))
  return (
    <Load query={board}>
      {(data) => {
        const shown = data.tiles.filter((t) => t.chart)
        const charts = shown.map((t) => t.chart!)
        const dates = shown.map((t) => t.received_at!).toSorted()
        const [first, last] = [dates[0], dates.at(-1)]
        const span = first && last ? (calendarDay(first) === calendarDay(last) ? `Data of ${calendarDay(first)}.` : `Data of ${calendarDay(first)} to ${calendarDay(last)}.`) : 'No figures yet.'
        return (
          <Report title={data.name} back={`/dashboards/${data.id}`} facts={`${data.project_name}. ${span}`}>
            <Part title="Summary"><ul className="report-list">{shown.map((t) => <li key={t.id}>{t.chart!.title}.</li>)}</ul></Part>
            <Part title="Charts"><div className="report-charts">{data.tiles.map((t) => <TileCard key={t.id} tile={t} printed />)}</div></Part>
            <Part title="Quality of the data">
              <ul className="report-list">{[...new Map(shown.map((t) => [t.run_id, t])).values()].map((t) => <li key={t.run_id}>{t.dataset_name}, version {t.dataset_version}: <Link to={`/runs/${t.run_id}/report`}>see the full report of this data</Link>, with its gaps and removed rows.</li>)}</ul>
            </Part>
            <Part title="Appendix: how this was worked out" appendix><div className="stack"><Methods charts={charts} /><h3>Words used</h3><Glossary names={WORDS} /></div></Part>
          </Report>
        )
      }}
    </Load>
  )
}
