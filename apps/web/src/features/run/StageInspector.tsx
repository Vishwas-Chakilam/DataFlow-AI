import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { queries } from '../../api/queries'
import type { NodeSpec, NodeView, Run } from '../../api/types'
import { count, duration, factValue, humanize, percent, secondsBetween, when } from '../../components/format'
import { Icon } from '../../components/Icon'
import { ErrorNote, Note, Proportion, Status, type Part } from '../../components/ui'
import { ATTEMPT, errorWord, NODE_STATE, progressWord } from '../../components/words'
import { tabFor } from '../results/logic'
import { Decisions, More } from '../results/parts'

/** Everything recorded about one stage: what it is for, what it did with the rows, and why. */
export function StageInspector({ run, node, spec, title }: { run: Run; node: NodeView; spec?: NodeSpec; title: string }) {
  const { receipt } = node
  const decisions = receipt?.decisions ?? []
  const settings = Object.entries(run.plan.graph.nodes.find((n) => n.id === node.node_id)?.params ?? {})
  const checks = receipt?.checks ?? []
  const took = node.started_at && node.finished_at ? duration(secondsBetween(node.started_at, node.finished_at)) : null
  return (
    <section className="run-stage" aria-label={title}>
      <header><h2>{title}</h2><Status label={NODE_STATE[node.state]} /></header>
      {spec && <p className="muted">{spec.purpose}.</p>}
      {node.state === 'active' && <p className="tnum">{progressWord(node.progress_code)}{node.progress > 0 && `, ${percent(Math.min(node.progress, 1))}`}{node.attempts > 1 && ` (attempt ${node.attempts})`}</p>}
      {node.state === 'queued' && <p className="muted">{(run.plan.graph.edges ?? []).some((e) => e.target === node.node_id) ? 'It starts when the stages before it finish.' : 'It starts as soon as a worker is free.'}</p>}
      {node.reason && node.state !== 'completed' && <Note tone={node.state === 'failed' || node.state === 'waiting' ? 'attention' : 'neutral'} icon={node.state === 'failed' ? 'alert' : NODE_STATE[node.state].icon}>{node.reason}</Note>}
      {node.reason && node.state === 'completed' && <p className="muted">{node.reason}</p>}
      {(receipt?.warnings ?? []).map((w) => <Note key={w} tone="attention" icon="alert">{w}</Note>)}
      {receipt?.rows && <Rows rows={receipt.rows} kept={node.state === 'completed' ? 'Passed on' : node.state === 'waiting' ? 'Ready to pass on' : 'Usable, but not passed on'} />}
      {checks.length > 0 && (
        <div>
          <h3>Checks</h3>
          <ul className="run-checks">
            {checks.map((c) => (
              <li key={`${c.rule_id}.${c.label}`}>
                <span className={c.passed ? 'tone-good' : 'tone-attention'}><Icon name={c.passed ? 'check' : 'alert'} size={16} /><span className="sr-only">{c.passed ? 'Passed' : 'Needs attention'}</span></span>
                <span>{c.label}{c.detail && <span className="hint">{c.detail}</span>}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {node.state === 'completed' && receipt && <Link className="link" to={`/runs/${run.id}/${tabFor(node.kind)}`}>See the result<Icon name="arrow" size={15} /></Link>}
      <div>
        {decisions.length > 0 && <More title={`Decisions (${decisions.length})`}><Decisions items={decisions} /></More>}
        {settings.length > 0 && (
          <More title="Settings used">
            <dl className="facts">{settings.map(([k, v]) => <div className="fact-pair" key={k}><dt>{humanize(k)}</dt><dd>{factValue(k, v)}</dd></div>)}</dl>
          </More>
        )}
        {node.attempts > 0 && <More title={`Attempts (${node.attempts})`}><Attempts run={run} nodeId={node.node_id} /></More>}
        {receipt && (
          <More title="Technical record">
            <dl className="facts">
              {took && <div className="fact-pair"><dt>Time taken</dt><dd>{took}</dd></div>}
              {typeof receipt.metrics?.peak_memory_mb === 'number' && <div className="fact-pair"><dt>Peak memory</dt><dd>{count(receipt.metrics.peak_memory_mb)} MB</dd></div>}
              <div className="fact-pair"><dt>Recipe</dt><dd>{receipt.recipe_version}</dd></div>
              {Object.entries(receipt.input_digests ?? {}).map(([k, v]) => <div className="fact-pair" key={k}><dt>Input {k}</dt><dd><code className="digest" title={v}>{v.slice(0, 12)}</code></dd></div>)}
            </dl>
          </More>
        )}
      </div>
    </section>
  )
}

function Rows({ rows, kept }: { kept: string; rows: NonNullable<NonNullable<NodeView['receipt']>['rows']> }) {
  const parts: Part[] = [
    { label: kept, value: rows.output, tone: 'kept' },
    { label: 'Repeats merged', value: rows.merged ?? 0, tone: 'merged' },
    { label: 'Held back', value: rows.quarantined ?? 0, tone: 'held' },
    { label: 'Unreadable, set aside', value: rows.rejected ?? 0, tone: 'rejected' },
  ]
  const shown = parts.filter((p, i) => i === 0 || p.value > 0)
  return (
    <div className="run-rows-in">
      <h3>{count(rows.input)} rows in</h3>
      <Proportion parts={shown} total={rows.input} label={shown.map((p) => `${p.label} ${count(p.value)}`).join(', ')} />
      <ul>{shown.map((p) => <li key={p.label}><span><span className={`swatch part-${p.tone}`} />{p.label}</span><span className="tnum">{count(p.value)}</span></li>)}</ul>
    </div>
  )
}

function Attempts({ run, nodeId }: { run: Run; nodeId: string }) {
  const query = useQuery(queries.attempts(run.id))
  if (query.error && !query.data) return <ErrorNote error={query.error} retry={() => void query.refetch()} />
  return (
    <ol className="rows">
      {(query.data ?? []).filter((a) => a.node_id === nodeId).map((a) => (
        <li key={`${a.started_at}.${a.worker}`}>
          <div className="grow">
            <Status small label={ATTEMPT[a.outcome] ?? { word: humanize(a.outcome), tone: 'neutral', icon: 'info' }} />
            <p className="sub">{a.error_code && a.outcome === 'failed' && `${errorWord(a.error_code)}. `}{when(a.started_at)}{a.finished_at && `, ${duration(secondsBetween(a.started_at, a.finished_at))}`}{a.queue_seconds !== null && a.queue_seconds >= 1 && `, after waiting ${duration(a.queue_seconds)}`}</p>
          </div>
        </li>
      ))}
    </ol>
  )
}
