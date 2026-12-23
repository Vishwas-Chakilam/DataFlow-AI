import type { UseQueryResult } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import type { Decision, Run } from '../../api/types'
import { count, factValue, humanize, percent } from '../../components/format'
import { Empty, Load, Proportion } from '../../components/ui'
import { sumOf, whyMissing, type Share } from './logic'

export function Section({ title, hint, aside, children }: { title: string; hint?: ReactNode; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="section">
      <header><h2>{title}</h2>{aside}{hint && <p className="hint">{hint}</p>}</header>
      {children}
    </section>
  )
}

/** A result that a stage writes: loading, failed, not there yet and there. */
export function Result<T>({ query, run, kinds, children }: { query: UseQueryResult<T | null>; run: Run; kinds: string[]; children: (data: T) => ReactNode }) {
  return <Load query={query}>{(data) => (data === null ? <Missing run={run} kinds={kinds} /> : children(data))}</Load>
}

export function Missing({ run, kinds }: { run: Run; kinds: string[] }) {
  const why = whyMissing(run, kinds)
  return <Empty icon={why.icon} title={why.title}>{why.text}</Empty>
}

/** A whole split into parts, with every figure in text beside it. */
export function RowParts({ rows, total, label }: { rows: Share[]; total: number; label: string }) {
  const shown = rows.filter((r, i) => i === 0 || r.value > 0)
  const agree = sumOf(rows) === total
  return (
    <div className="row-parts">
      <Proportion parts={shown} total={total} label={`${label}: ${shown.map((r) => `${r.label} ${count(r.value)}`).join(', ')}`} />
      <dl>
        {shown.map((r) => (
          <div key={r.label}>
            <dt><span className={`swatch part-${r.tone}`} /><span>{r.label}{r.note && <span className="hint">{r.note}</span>}</span></dt>
            <dd>{count(r.value)}<span className="muted">{percent(r.value, total)}</span></dd>
          </div>
        ))}
        <div className="row-total">
          <dt>{label}</dt>
          <dd>{count(total)}<span className="muted">{agree ? 'adds up' : `differs by ${count(Math.abs(total - sumOf(rows)))}`}</span></dd>
        </div>
      </dl>
    </div>
  )
}

/** Decisions Luna made, each with its reason, rule and measured facts. */
export function Decisions({ items }: { items: Decision[] }) {
  return (
    <ul className="rows">
      {items.map((d, i) => {
        const facts = Object.entries(d.facts ?? {})
        return (
          <li key={i}>
            <div className="grow">
              <p>{d.reason}</p>
              {facts.length > 0 && <p className="sub wrap">{facts.map(([k, v]) => `${humanize(k)}: ${factValue(k, v)}`).join(' · ')}</p>}
            </div>
            <code className="digest">{d.rule_id}</code>
          </li>
        )
      })}
    </ul>
  )
}

export function More({ title, children }: { title: string; children: ReactNode }) {
  return <details className="more"><summary>{title}</summary>{children}</details>
}
