import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { queries } from '../../api/queries'
import type { Run, SummaryView } from '../../api/types'
import { plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Aurora, Note } from '../../components/ui'
import { About } from './About'
import { TopFindings } from './Insights'
import { summaryRows, tabFor, type Tab } from './logic'
import { Result, RowParts, Section } from './parts'

const LINK: Record<Tab, string> = { overview: '', data: 'See data quality', insights: 'See the findings', model: 'See the model report', downloads: 'Go to downloads', changes: 'See what changed' }
const TONE = { good: { icon: 'done', tone: 'tone-good' }, attention: { icon: 'alert', tone: 'tone-attention' }, neutral: { icon: 'info', tone: 'tone-neutral' } } as const

export function Overview({ run }: { run: Run }) {
  const summary = useQuery(queries.summary(run.id))
  return (
    <Result query={summary} run={run} kinds={['publish']}>
      {(view) => {
        const kinds = new Map(run.nodes.map((n) => [n.node_id, n.kind]))
        // The decision above and the charts below already say these.
        const rest = view.findings.filter((f) => !['train', 'export', 'explore'].includes(kinds.get(f.node_id) ?? ''))
        return (
          <>
            <DecisionPanel run={run} view={view} />
            {run.status === 'completed_partial' && <div className="after-decision"><Note tone="attention" icon="alert">Some stages did not finish, so this summary covers only what did. The plan shows which, and why.</Note></div>}
            <About run={run} />
            <TopFindings run={run} />
            <Section title="Where every row went" hint="Counted from the file you uploaded.">
              <RowParts rows={summaryRows(view)} total={view.source_rows} label="Rows in the file" />
            </Section>
            {rest.length > 0 && (
              <Section title="Also worth knowing">
                <ul className="rows">
                  {rest.map((f, i) => {
                    const tab = tabFor(kinds.get(f.node_id))
                    return (
                      <li key={i} className="finding">
                        <span className={TONE[f.tone].tone}><Icon name={TONE[f.tone].icon} /></span>
                        <div className="grow"><p className="title">{f.title}</p><p className="sub">{f.detail}</p></div>
                        {LINK[tab] && <Link className="link" to={`/runs/${run.id}/${tab}`}>{LINK[tab]}</Link>}
                      </li>
                    )
                  })}
                </ul>
              </Section>
            )}
          </>
        )
      }}
    </Result>
  )
}

/** The answer first: can this be used, why, and what to do next. */
function DecisionPanel({ run, view }: { run: Run; view: SummaryView }) {
  const asked = view.model_outcome !== 'not_requested'
  const model = useQuery({ ...queries.model(run.id), enabled: asked })
  const exported = run.nodes.some((n) => n.kind === 'export' && n.state === 'completed')
  const ready = model.data?.models?.filter((m) => m.status === 'ready').length ?? 1
  if (view.model_outcome === 'qualified' && exported) {
    return (
      <Aurora className="decision">
        <h2>{ready > 1 ? `${ready} models are ready to use` : 'Your model is ready to use'}</h2>
        <p className="lead">{view.model_reason}</p>
        <p className="muted">The copy you download was checked against the trained one and gave the same answers.</p>
        <div className="actions">
          <Link className="btn primary" to={`/runs/${run.id}/downloads`}><Icon name="download" size={16} />{ready > 1 ? 'Get the models' : 'Get the model'}</Link>
          <Link className="btn" to={`/runs/${run.id}/model`}>{ready > 1 ? 'Compare them' : 'How good is it?'}</Link>
          <Link className="btn" to={`/runs/${run.id}/report`}>Read the report</Link>
        </div>
      </Aurora>
    )
  }
  const title = !asked ? 'Your findings are ready'
    : view.model_outcome === 'qualified' ? 'The model passed its test but was not released'
      : view.model_outcome === 'not_qualified' ? 'No model was released'
        : 'No model was trained'
  return (
    <section className="decision plain">
      <h2>{title}</h2>
      <p className="lead">{view.model_reason}</p>
      <p className="muted">{plural(view.analyzed_rows, 'row')} analyzed. {asked ? 'The findings and the data checks below are still valid.' : 'To train a model, start a run that says what to predict and when.'}</p>
      <div className="actions">
        <Link className="btn primary" to={`/runs/${run.id}/insights`}>See all findings</Link>
        {asked ? <Link className="btn" to={`/runs/${run.id}/model`}>See why</Link> : <Link className="btn" to={`/runs/${run.id}/downloads`}>Download results</Link>}
        <Link className="btn" to={`/runs/${run.id}/report`}>Read the report</Link>
      </div>
    </section>
  )
}
