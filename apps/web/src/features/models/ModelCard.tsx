import { useMutation } from '@tanstack/react-query'
import { api, call } from '../../api/client'
import type { Artifact, ModelView, ParityView } from '../../api/types'
import { bytes, count, decimal, duration, humanize, percent } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Table } from '../../components/Table'
import { ErrorNote, Status } from '../../components/ui'
import { metricWord, score3 } from '../results/logic'
import { More } from '../results/parts'
import { ForecastChart } from './ForecastChart'
import { RESULT, type ModelResult } from './logic'

/** The link is signed for this person and expires soon, so it is asked for only when needed. */
export function useDownload(file: Artifact | undefined) {
  return useMutation({
    mutationFn: () => call(api.POST('/api/v1/artifacts/{artifact_id}/download', { params: { path: { artifact_id: file!.id } } })),
    onSuccess: ({ url }) => { Object.assign(document.createElement('a'), { href: url, download: file!.name }).click() },
  })
}

export function ModelCard({ model, view, file, checked, open }: {
  model: ModelResult; view: ModelView; file?: Artifact; checked?: NonNullable<ParityView['models']>[number]; open: boolean
}) {
  const download = useDownload(file)
  const problem = checked && !checked.passed ? checked.reason : null
  return (
    <article className={`model-card${model.recommended ? ' recommended' : ''}`}>
      <header>
        <div className="grow">
          <h3>{model.name}</h3>
          <p className="marks">{model.recommended && <span className="badge">Luna recommends this one</span>}<Status label={RESULT[model.status]} small /></p>
        </div>
        {file && (file.downloadable
          ? <button type="button" className={model.recommended ? 'btn primary' : 'btn'} disabled={download.isPending} onClick={() => download.mutate()}><Icon name="download" size={16} />Download<span className="sr-only"> {model.name}</span></button>
          : <span className="withheld"><Icon name="lock" size={15} />{file.withheld_reason ?? 'You cannot download this file.'}</span>)}
      </header>
      <p className="headline">{model.headline}</p>
      {model.comparison && <p className="muted">{model.comparison}</p>}
      {model.why && <p>{model.why}</p>}
      {model.note && <p className="hint">{model.note}</p>}
      {problem && <p className="tone-attention">No download: {problem}</p>}
      {download.isError && <ErrorNote error={download.error} />}
      {model.status === 'ready' && (model.forecast?.length ?? 0) > 0 && (open || model.recommended) && (
        <ForecastChart past={view.history ?? []} ahead={model.forecast!} period={view.period ?? 'day'} unit={view.metric_unit ?? null} />
      )}
      {model.status === 'ready' && (
        <details className="more" open={open}>
          <summary>What drives it, where it is weak, when not to use it</summary>
          <div className="model-about">
            <div>
              {(model.drivers?.length ?? 0) > 0 && <Drivers drivers={model.drivers!} />}
              {(model.groups?.length ?? 0) > 0 && <Groups groups={model.groups!} />}
              <h4>How it works</h4>
              <p>{model.how_it_works}</p>
            </div>
            <div>
              <h4>Where it is weak</h4>
              {model.weak_spots?.length ? <ul className="plain-list">{model.weak_spots.map((w) => <li key={w}>{w}</li>)}</ul> : <p>No group of records stood out as clearly worse. Small groups could not be judged.</p>}
              <h4>When not to use it</h4>
              <ul className="plain-list">{(model.avoid_when ?? []).map((w) => <li key={w}>{w}</li>)}</ul>
            </div>
          </div>
        </details>
      )}
      {model.status !== 'skipped' && <Technical model={model} view={view} file={file} checked={checked} />}
    </article>
  )
}

function Drivers({ drivers }: { drivers: NonNullable<ModelResult['drivers']> }) {
  const shown = drivers.filter((d) => d.share > 0).slice(0, 6)
  const top = shown[0]?.share ?? 1
  if (!shown.length) return null
  return (
    <>
      <h4>What it pays most attention to</h4>
      <ul className="drivers">
        {shown.map((d) => (
          <li key={d.column} title={`${d.column}: ${percent(d.share)} of the total effect of all fields`}>
            <span className="wrap">{d.column}</span>
            <span className="driver-bar"><i style={{ width: `${(82 * d.share) / top}%` }} /><b>{percent(d.share)}</b></span>
          </li>
        ))}
      </ul>
      <p className="hint">Share of the total effect of all fields. It shows what the model uses, not what causes the outcome.</p>
    </>
  )
}

function Groups({ groups }: { groups: NonNullable<ModelResult['groups']> }) {
  return (
    <>
      <h4>The groups it found</h4>
      <ul className="rows">
        {groups.map((g) => (
          <li key={g.label}><div className="grow"><p className="title">{g.label}</p><p className="sub">{g.highlights.join('; ') || 'Close to the average on every field.'}</p></div><span className="tnum">{count(g.size)} <span className="muted">{percent(g.share)}</span></span></li>
        ))}
      </ul>
    </>
  )
}

function Technical({ model, view, file, checked }: { model: ModelResult; view: ModelView; file?: Artifact; checked?: NonNullable<ParityView['models']>[number] }) {
  const metrics = Object.entries(model.metrics ?? {})
  const base = view.baseline_holdout_metrics ?? {}
  const c = model.confusion
  return (
    <More title="Technical details">
      <div className="stack">
        <dl className="facts">
          <dt>Method</dt><dd>{model.technical_name}</dd>
          {typeof model.fold_mean === 'number' && <><dt>{view.metric} in validation</dt><dd>{score3(model.fold_mean)}{typeof model.fold_std === 'number' && ` ± ${score3(model.fold_std)} between folds`}</dd></>}
          {model.interval && <><dt>95% interval</dt><dd>{score3(model.interval[0]!)} to {score3(model.interval[1]!)}</dd></>}
          {typeof model.threshold === 'number' && <><dt>Says “{view.positive_label}” from</dt><dd>{decimal(model.threshold)}. {view.threshold_rule}</dd></>}
          <dt>Training time</dt><dd>{duration(model.fit_seconds ?? 0)}</dd>
          {file && <><dt>Download</dt><dd>{file.name}, {bytes(file.bytes)}{model.has_onnx ? ', with a portable ONNX copy' : ', Python only'}</dd></>}
          {checked && <><dt>Checked</dt><dd>{checked.reason}</dd></>}
        </dl>
        {metrics.length > 0 && (
          <Table caption={`Scores of ${model.name}`} rows={metrics} rowKey={([k]) => k} columns={[
            { key: 'name', label: 'Measure', render: ([k]) => <>{metricWord(k).label}<span className="hint block">{metricWord(k).meaning}</span></> },
            { key: 'model', label: 'This model', numeric: true, render: ([, v]) => score3(v) },
            { key: 'baseline', label: 'Without a model', numeric: true, render: ([k]) => (base[k] === undefined ? '–' : score3(base[k])) },
          ]} />
        )}
        {c && <p>On {count((c.tp ?? 0) + (c.fp ?? 0) + (c.fn ?? 0) + (c.tn ?? 0))} held-out rows: {count(c.tp ?? 0)} found, {count(c.fn ?? 0)} missed, {count(c.fp ?? 0)} false alarms, {count(c.tn ?? 0)} rightly left alone.</p>}
        {(model.classes?.length ?? 0) > 0 && (
          <Table caption="Each answer" rows={model.classes!} rowKey={(r) => r.label} columns={[
            { key: 'label', label: 'Answer', render: (r) => r.label },
            { key: 'found', label: 'Found', numeric: true, render: (r) => percent(r.found) },
            { key: 'right', label: 'Right when it says so', numeric: true, render: (r) => (typeof r.right_when_said === 'number' ? percent(r.right_when_said) : '–') },
            { key: 'n', label: 'Rows', numeric: true, render: (r) => count(r.n) },
          ]} />
        )}
        {(model.subgroups?.length ?? 0) > 0 && (
          <Table caption="Score by group" rows={model.subgroups!} rowKey={(g) => `${g.column}-${g.group}`} columns={[
            { key: 'group', label: 'Group', render: (g) => `${g.column}: ${g.group}` },
            { key: 'metric', label: view.metric ?? 'Score', numeric: true, render: (g) => (typeof g.metric === 'number' ? score3(g.metric) : '–') },
            { key: 'n', label: 'Rows', numeric: true, render: (g) => count(g.n) },
          ]} />
        )}
        {(model.backtest?.length ?? 0) > 0 && (
          <Table caption="Test on the latest known periods" rows={model.backtest!} rowKey={(p) => p.start} columns={[
            { key: 'start', label: 'Period starting', render: (p) => p.start },
            { key: 'said', label: 'It would have said', numeric: true, render: (p) => decimal(p.value) },
            { key: 'was', label: 'What happened', numeric: true, render: (p) => { const real = view.history?.find((h) => h.start === p.start); return real ? decimal(real.value) : '–' } },
          ]} />
        )}
        {(model.calibration?.length ?? 0) > 0 && (
          <Table caption="Predicted against actual rate" rows={model.calibration!} rowKey={(_, i) => String(i)} columns={[
            { key: 'predicted', label: 'Predicted', numeric: true, render: (b) => percent(b.predicted) },
            { key: 'observed', label: 'Actually happened', numeric: true, render: (b) => percent(b.observed) },
            { key: 'n', label: 'Rows', numeric: true, render: (b) => count(b.n) },
          ]} />
        )}
        {Object.keys(model.residual_quantiles ?? {}).length > 0 && (
          <p className="hint">Actual minus predicted: {Object.entries(model.residual_quantiles ?? {}).map(([k, v]) => `${humanize(k)} ${decimal(v)}`).join(', ')}.</p>
        )}
      </div>
    </More>
  )
}
