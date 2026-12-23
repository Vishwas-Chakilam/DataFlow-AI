import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { queries } from '../../api/queries'
import type { Run } from '../../api/types'
import { count, duration } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Table } from '../../components/Table'
import { Load, Segmented, Status } from '../../components/ui'
import { ATTEMPT } from '../../components/words'
import { dependents } from './logic'
import { buildTimeline, rowText, scale, summary, type Row, type SpanKind, type Timeline } from './timeline'

const LEGEND: Record<SpanKind, string> = { waiting: 'Waiting', working: 'Working', failed: 'Failed or interrupted attempt', person: 'Waiting for a person' }

/** Where the time went, from the server's own records, which last as long as the run. */
export function TimelineTab({ run, titleOf }: { run: Run; titleOf: (id: string) => string }) {
  const query = useQuery(queries.timeline(run.id))
  const [shown, setShown] = useState<'chart' | 'table'>('chart')
  return (
    <Load query={query} rows={8}>
      {(view) => {
        const timeline = buildTimeline(view, run.nodes, titleOf, (id) => dependents(run.plan.graph, id).filter((n) => run.nodes.find((s) => s.node_id === n)?.state === 'skipped').map(titleOf))
        const trouble = timeline.rows.filter((r) => r.story)
        return (
          <div className="run-time">
            <div className="run-plan-bar">
              <p className="muted">{summary(timeline)}</p>
              <Segmented name="timeline-view" legend="Show the timeline as" hideLegend value={shown} onChange={setShown} options={[{ value: 'chart', label: 'Chart' }, { value: 'table', label: 'Table' }]} />
            </div>
            {shown === 'chart' ? <Waterfall timeline={timeline} /> : <Steps rows={timeline.rows} />}
            {trouble.length > 0 && (
              <section className="section">
                <header><h2>What went wrong, and what happened next</h2></header>
                <ul className="rows">{trouble.map((r) => <li key={r.id}><div className="grow"><p className="title">{r.title}</p><p>{r.story}</p></div></li>)}</ul>
              </section>
            )}
            {view.workflow_url && (
              <section className="section">
                <header><h2>Temporal</h2><p className="hint">Temporal is the engine that carries the run from step to step and repeats what fails. Its own dashboard shows every event of this run. It forgets finished runs after a while; the timeline above stays.</p></header>
                <a className="btn" href={view.workflow_url} target="_blank" rel="noreferrer">Open this run in Temporal<Icon name="right" size={15} /></a>
              </section>
            )}
          </div>
        )
      }}
    </Load>
  )
}

function Waterfall({ timeline }: { timeline: Timeline }) {
  const [open, setOpen] = useState<string | null>(null)
  const axis = scale(timeline)
  const kinds = (Object.keys(LEGEND) as SpanKind[]).filter((k) => timeline.rows.some((r) => r.spans.some((s) => s.kind === k)))
  const place = (from: number, to: number) => ({ left: `${axis.at(from) * 100}%`, width: `${Math.max(0, axis.at(to) - axis.at(from)) * 100}%` })
  return (
    <figure className="wf">
      <ul className="wf-legend">{kinds.map((k) => <li key={k}><span className={`wf-key wf-${k}`} />{LEGEND[k]}</li>)}</ul>
      <div className="wf-plot" onPointerLeave={() => setOpen(null)}>
        <div className="wf-axis" aria-hidden="true"><div>{axis.ticks.map((t) => <span key={t.label} style={{ left: `${t.at * 100}%` }}>{t.label}</span>)}</div></div>
        <ul>
          {timeline.rows.map((row, i) => (
            <li key={row.id} className={open === row.id ? 'wf-row is-open' : 'wf-row'} tabIndex={0} aria-label={rowText(row)}
              onPointerEnter={() => setOpen(row.id)} onFocus={() => setOpen(row.id)} onBlur={() => setOpen(null)} onKeyDown={(e) => { if (e.key === 'Escape') setOpen(null) }}>
              <span className="wf-name">{row.title}{row.attempts > 1 && <span className="hint">{count(row.attempts)} attempts</span>}</span>
              <span className="wf-track">
                {axis.ticks.map((t) => <span key={t.label} className="wf-grid" style={{ left: `${t.at * 100}%` }} />)}
                {row.spans.map((s, n) => <span key={n} className={`wf-span wf-${s.kind}`} style={place(s.from, s.to)} />)}
              </span>
              <span className="wf-total tnum">{duration(row.waited + row.worked + row.person)}</span>
              {open === row.id && (
                <span className={i > timeline.rows.length / 2 && i > 2 ? 'wf-tip is-above' : 'wf-tip'} aria-hidden="true">
                  <strong>{row.title}</strong>
                  {row.spans.map((s, n) => <span key={n}><span className={`wf-key wf-${s.kind}`} />{s.text}</span>)}
                </span>
              )}
            </li>
          ))}
        </ul>
      </div>
      <figcaption className="hint">
        Time since the run was created. A step with nothing before its bar was waiting for the steps ahead of it.
        {axis.cuts.length > 0 && ` Long waits are drawn short to keep the work visible: ${axis.cuts.map((c) => duration(c.hidden)).join(' and ')} not drawn.`}
      </figcaption>
    </figure>
  )
}

const Steps = ({ rows }: { rows: Row[] }) => (
  <Table caption="Time spent in each step" rows={rows} rowKey={(r) => r.id} empty="No step has started yet." columns={[
    { key: 'step', label: 'Step', render: (r) => r.title },
    { key: 'result', label: 'Result', render: (r) => (r.outcome ? <Status small label={ATTEMPT[r.outcome]!} /> : '–') },
    { key: 'attempts', label: 'Attempts', numeric: true, sort: (r) => r.attempts, render: (r) => (r.attempts ? count(r.attempts) : '–') },
    { key: 'waited', label: 'Waited', numeric: true, sort: (r) => r.waited, render: (r) => duration(r.waited) },
    { key: 'worked', label: 'Worked', numeric: true, sort: (r) => r.worked, render: (r) => duration(r.worked) },
    { key: 'person', label: 'For a person', numeric: true, sort: (r) => r.person, render: (r) => (r.person ? duration(r.person) : '–') },
  ]} detail={(r) => <ul>{r.spans.map((s, i) => <li key={i}>{s.text}</li>)}</ul>} />
)
