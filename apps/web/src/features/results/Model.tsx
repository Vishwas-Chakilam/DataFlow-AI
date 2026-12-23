import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { queries } from '../../api/queries'
import type { ModelView, Run } from '../../api/types'
import { count, percent, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Table } from '../../components/Table'
import { Empty, Load, Note } from '../../components/ui'
import { modelSteps } from '../models/logic'
import { ModelCard } from '../models/ModelCard'
import '../models/models.css'
import { modelRows, score3, scores, sumOf } from './logic'
import { Decisions, More, Result, RowParts, Section } from './parts'

const OUTCOME = {
  qualified: { icon: 'done', tone: 'good' }, not_qualified: { icon: 'alert', tone: 'attention' }, ineligible: { icon: 'skip', tone: 'neutral' },
} as const

export function Model({ run }: { run: Run }) {
  const asked = run.has_prediction_contract
  const model = useQuery({ ...queries.model(run.id), enabled: asked })
  const train = run.nodes.find((n) => n.kind === 'train')
  if (!asked) {
    return <Empty icon="train" title="No model was asked for" action={<Link className="btn primary" to={`/models?dataset=${run.dataset_version_id}`}>See what this data can predict</Link>}>This run described the data. Models are trained separately, from the goals that the data supports.</Empty>
  }
  if (model.data === null && train && ['queued', 'active'].includes(train.state)) return <Training run={run} />
  return <Result query={model} run={run} kinds={['train']}>{(view) => <Finished run={run} view={view} />}</Result>
}

/** One line per chosen model while they are trained. */
function Training({ run }: { run: Run }) {
  const algorithms = useQuery(queries.algorithms())
  return (
    <Section title={run.title ?? 'Training your models'} hint="Every model learns from the same past records and is tested on the same newer ones. You can leave this page; the work continues.">
      <Load query={algorithms} rows={3}>{(all) => (
        <ul className="rows" aria-label="Models being trained">
          {modelSteps(run, all).map((s) => (
            <li key={s.key}>
              <span className={s.state === 'done' ? 'tone-good' : s.state === 'working' ? 'tone-active' : 'tone-neutral'}><Icon name={s.state === 'done' ? 'done' : s.state === 'working' ? 'ring' : 'queued'} /></span>
              <div className="grow"><p className="title">{all.find((a) => a.key === s.key)?.name ?? s.key}</p></div>
              <span className="muted">{s.word}</span>
            </li>
          ))}
        </ul>
      )}</Load>
    </Section>
  )
}

function Finished({ run, view }: { run: Run; view: ModelView }) {
  const files = useQuery(queries.artifacts(run.id))
  const parity = useQuery(queries.parity(run.id))
  const outcome = OUTCOME[view.outcome]
  const models = view.models ?? []
  const ready = models.filter((m) => m.status === 'ready')
  // Runs from before several models could be trained hold one model and its scores only.
  const earlier = models.length === 0 && view.outcome === 'qualified'
  const score = earlier ? scores(view) : null
  const title = earlier ? 'The model is better than having no model' : ready.length ? `${plural(ready.length, 'model')} ${ready.length === 1 ? 'is' : 'are'} better than having no model` : view.outcome === 'ineligible' ? 'There was not enough to learn from' : 'No model was good enough'
  const packing = run.nodes.some((n) => n.kind === 'export' && ['queued', 'active'].includes(n.state))
  return (
    <>
      <section className="verdict">
        <p className="muted">{view.title ?? (view.target && `Predict ${view.target}`)}</p>
        <h2 className={`tone-${outcome.tone}`}><Icon name={outcome.icon} size={22} />{title}</h2>
        <p className="lead">{view.outcome_reason}</p>
        {score && <p>{score.name} on records it never saw: {score3(score.model)}{score.baseline !== null && `, against ${score3(score.baseline)} without a model`}.</p>}
        {earlier && <p><Link className="btn" to={`/runs/${run.id}/downloads`}>Go to the download</Link></p>}
        {packing && ready.length > 0 && <Note tone="active" icon="ring">Packing the downloads. Each one is opened in a separate process and must give the same answers before it is offered.</Note>}
        {ready.length > 0 && <p className="hint">The downloads are Python files. Opening a pickle file runs code, so open only files that come from people you trust. Each download explains how to use it, step by step.</p>}
      </section>
      {models.length > 0 && (
        <div className="model-list">
          {models.map((m) => (
            <ModelCard key={m.recipe} model={m} view={view} open={Boolean(m.recommended)} checked={parity.data?.models?.find((p) => p.recipe === m.recipe)}
              file={files.data?.find((f) => f.kind === 'bundle' && f.name === m.file_name)} />
          ))}
        </div>
      )}
      {(view.limitations?.length ?? 0) > 0 && (
        <Section title="Know before you use them"><ul className="limits">{view.limitations!.map((l) => <li key={l}><Icon name="alert" size={16} />{l}</li>)}</ul></Section>
      )}
      <Evidence view={view} />
    </>
  )
}

function Evidence({ view }: { view: ModelView }) {
  const rows = modelRows(view)
  const candidates = view.candidates ?? []
  const excluded = view.features_excluded ?? []
  const environment = Object.entries(view.environment ?? {})
  return (
    <Section title="How they were tested" hint={view.split_description}>
      {sumOf(rows) > 0 && <RowParts rows={rows} total={sumOf(rows)} label={view.task === 'forecast' ? 'Periods' : 'Cleaned rows'} />}
      {typeof view.prevalence_train === 'number' && typeof view.prevalence_holdout === 'number' && (
        <p className="hint">“{view.positive_label}” is {percent(view.prevalence_train)} of training rows and {percent(view.prevalence_holdout)} of held-out rows.</p>
      )}
      {(view.features_used?.length ?? 0) + excluded.length > 0 && (
        <More title={`Fields: ${count(view.features_used?.length ?? 0)} used, ${count(excluded.length)} left out`}>
          {view.features_used && view.features_used.length > 0 && <p><span className="muted">Used: </span>{view.features_used.join(', ')}</p>}
          {excluded.length > 0 && <Decisions items={excluded} />}
        </More>
      )}
      {candidates.length > 0 && (
        <More title="Technical comparison">
          <p className="hint">Average {view.metric} over {plural(Math.max(...candidates.map((c) => c.fold_scores.length)), 'validation fold')}, before the final test was opened. {view.metric_direction === 'lower' ? 'Lower' : 'Higher'} is better.</p>
          <Table caption="Models compared" rows={candidates} rowKey={(c) => c.recipe} columns={[
            { key: 'name', label: 'Method', render: (c) => c.name },
            { key: 'mean', label: 'Average', numeric: true, render: (c) => (c.fold_scores.length ? score3(c.mean) : '–') },
            { key: 'std', label: 'Spread between folds', numeric: true, render: (c) => (c.fold_scores.length ? score3(c.std) : '–') },
            { key: 'status', label: 'Result', render: (c) => <>{{ selected: 'Recommended', evaluated: 'Compared', skipped: 'Skipped', failed: 'Failed' }[c.status]}{c.note && <span className="hint block">{c.note}</span>}</> },
          ]} />
        </More>
      )}
      {environment.length > 0 && (
        <More title="Reproduce this result">
          <dl className="facts">
            {typeof view.seed === 'number' && <div className="fact-pair"><dt>Seed</dt><dd>{view.seed}</dd></div>}
            {environment.map(([k, v]) => <div key={k} className="fact-pair"><dt>{k.replaceAll('_', ' ')}</dt><dd>{v}</dd></div>)}
            {Object.entries(view.membership_fingerprints ?? {}).map(([k, v]) => <div key={k} className="fact-pair"><dt>Rows, {k.replaceAll('_', ' ')}</dt><dd><code>{v}</code></dd></div>)}
          </dl>
        </More>
      )}
    </Section>
  )
}

/** Shown on the downloads tab when there is no bundle. */
export function WhyNoModel({ run }: { run: Run }) {
  const model = useQuery({ ...queries.model(run.id), enabled: run.has_prediction_contract })
  if (!run.has_prediction_contract) return null
  return <Load query={model} rows={1}>{(view) => (view && view.outcome !== 'qualified' ? <Note>There is no model to download. {view.outcome_reason}</Note> : null)}</Load>
}
