import { useState } from 'react'
import type { ActivityView } from '../../api/types'
import { count, plural } from '../../components/format'
import { Table } from '../../components/Table'
import { Segmented } from '../../components/ui'
import { failureRows } from './system'

const hour = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
const day = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' })

/** One small chart per reason, all on one scale, so a reason keeps its place and needs no colour of its own. */
export function Failures({ view }: { view: ActivityView }) {
  const [shown, setShown] = useState<'chart' | 'table'>('chart')
  const { starts, rows, most } = failureRows(view)
  const name = (start: string) => (view.step === 'hour' ? hour : day).format(new Date(start))
  return (
    <div>
      <header className="ops-chart-head">
        <h3>Failed attempts by reason</h3>
        {rows.length > 0 && <Segmented name="failures-view" legend="Show failed attempts as" hideLegend value={shown} onChange={setShown} options={[{ value: 'chart', label: 'Chart' }, { value: 'table', label: 'Table' }]} />}
      </header>
      {rows.length === 0 ? <p className="muted">No attempt failed in this period.</p> : shown === 'table' ? (
        <Table caption="Failed attempts by reason" rows={starts.map((s, i) => ({ s, i })).filter(({ i }) => rows.some((r) => r.counts[i]))} rowKey={({ s }) => s} columns={[
          { key: 'when', label: view.step === 'hour' ? 'Hour' : 'Day (UTC)', render: ({ s }) => name(s) },
          ...rows.map((r) => ({ key: r.code, label: r.name, numeric: true, render: ({ i }: { i: number }) => count(r.counts[i]!) })),
        ]} />
      ) : (
        <>
          <ul className="ops-failures">{rows.map((r) => <Reason key={r.code} row={r} most={most} names={starts.map(name)} />)}</ul>
          <div className="ops-failure-axis" aria-hidden="true"><span>{name(starts[0]!)}</span><span>{name(starts.at(-1)!)}</span></div>
          <p className="hint">Each bar is one {view.step === 'hour' ? 'hour' : 'day, in UTC'}; the tallest is {count(most)}. A failed attempt is usually tried again, so not each of these failed a run.</p>
        </>
      )}
    </div>
  )
}

function Reason({ row, most, names }: { row: { name: string; total: number; counts: number[] }; most: number; names: string[] }) {
  const [at, setAt] = useState<number | null>(null)
  const step = (by: number) => setAt((now) => Math.min(names.length - 1, Math.max(0, (now ?? names.length - 1) + by)))
  return (
    <li>
      <span>{row.name}<span className="hint">{plural(row.total, 'time')}</span></span>
      <div className="ops-columns" tabIndex={0} role="img" aria-label={`${row.name}: ${row.counts.flatMap((n, i) => (n ? [`${names[i]}, ${n}`] : [])).join('; ')}`}
        onFocus={() => setAt(row.counts.findLastIndex((n) => n > 0))} onBlur={() => setAt(null)} onPointerLeave={() => setAt(null)}
        onKeyDown={(e) => { if (e.key === 'ArrowLeft') { e.preventDefault(); step(-1) } else if (e.key === 'ArrowRight') { e.preventDefault(); step(1) } else if (e.key === 'Escape') setAt(null) }}>
        {row.counts.map((n, i) => <span key={i} className={at === i ? 'is-open' : undefined} onPointerEnter={() => setAt(i)}><span style={{ height: `${(n / most) * 100}%` }} /></span>)}
        {at !== null && <span className="ops-tip" style={at > names.length / 2 ? { right: `${(1 - at / names.length) * 100}%` } : { left: `${((at + 1) / names.length) * 100}%` }}><strong>{names[at]}</strong>{plural(row.counts[at]!, 'failed attempt')}</span>}
      </div>
    </li>
  )
}
