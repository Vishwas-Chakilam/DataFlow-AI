import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import type { ChartSpec } from '../../api/types'
import { chartSpec, chartTable, describeMark, drawable } from '../../components/chart/spec'
import { fileName, saveText, toCsv } from '../../components/csv'
import { count, plural, precise } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Table } from '../../components/Table'
import { Segmented } from '../../components/ui'

interface Tip { x: number; y: number; lines: [string, string] }

/** The chart engine is a large download, so it is fetched when the first chart is shown. */
const engine = () => Promise.all([import('vega'), import('vega-lite'), import('vega-interpreter')])

function Plot({ chart, onFail }: { chart: ChartSpec; onFail: () => void }) {
  const box = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  const [tip, setTip] = useState<Tip | null>(null)

  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => { if (entry) setWidth(Math.floor(entry.contentRect.width)) })
    observer.observe(box.current!)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (width === 0) return
    let live = true
    let clear = () => {}
    engine().then(async ([vega, lite, { expressionInterpreter }]) => {
      if (!live) return
      // Expressions are walked as a syntax tree. Nothing is compiled from a string, so the page needs no unsafe-eval.
      const runtime = vega.parse(lite.compile(chartSpec(chart, width)).spec, undefined, { ast: true })
      const view = new vega.View(runtime, { expr: expressionInterpreter, renderer: 'svg', container: canvas.current!, hover: true })
      view.tooltip((_: unknown, event: MouseEvent, __: unknown, value: unknown) => {
        const index = typeof value === 'object' && value !== null && 'i' in value ? Number(value.i) : -1
        const lines = describeMark(chart, index)
        const frame = box.current?.getBoundingClientRect()
        setTip(lines && frame ? { x: event.clientX - frame.left, y: event.clientY - frame.top, lines } : null)
      })
      clear = () => view.finalize()
      await view.runAsync()
    }).catch(() => { if (live) onFail() })
    return () => { live = false; clear() }
  }, [chart, width, onFail])

  return (
    <div className="plot" ref={box} onPointerLeave={() => setTip(null)}>
      <div ref={canvas} role="img" aria-label={`${chart.title}. The Table view lists every value.`} />
      {tip && (
        <div className="plot-tip" style={{ top: tip.y, ...(tip.x > width / 2 ? { right: width - tip.x + 12 } : { left: tip.x + 12 }) }}>
          <strong>{tip.lines[0]}</strong><span>{tip.lines[1]}</span>
        </div>
      )}
    </div>
  )
}

const cell = (value: string | number | null | undefined) => (value === null || value === undefined ? 'Not shown' : typeof value === 'number' ? precise(value) : value)

interface CardProps {
  chart: ChartSpec
  /** Replaces the sentence above the chart, for a dashboard. */
  heading?: string | null
  /** Shown between the heading and the chart. */
  about?: ReactNode
  /** Extra buttons, such as adding the chart to a dashboard. */
  children?: ReactNode
  /** For a report: no buttons, and the method goes to the appendix. */
  printed?: boolean
}

export function ChartCard({ chart, heading, about, children, printed }: CardProps) {
  const [view, setView] = useState<'chart' | 'table'>('chart')
  const [failed, setFailed] = useState(false)
  const canDraw = drawable(chart) && !failed
  const { header, rows } = chartTable(chart)
  const fail = useCallback(() => setFailed(true), [])
  const title = heading ?? chart.title
  return (
    <article className="chart-card">
      <header>
        <h3>{title}</h3>
        {heading && heading !== chart.title && <p>{chart.title}</p>}
        <p className="hint">{chart.detail ?? chart.question}</p>
        {about}
      </header>
      {canDraw && view === 'chart' ? <Plot chart={chart} onFail={fail} /> : (
        <div className="chart-table">
          <Table caption={title} rows={rows} rowKey={(_, i) => String(i)}
            columns={header.map((label, i) => ({ key: String(i), label, numeric: typeof rows.find((r) => r[i] !== null)?.[i] === 'number', render: (r: (string | number | null)[]) => cell(r[i]) }))} />
        </div>
      )}
      <div className="chart-notes">
        {chart.scope && <p>{chart.scope}</p>}
        {chart.caveat && <p className={chart.evidence === 'thin' ? 'chart-caution' : 'muted'}>{chart.evidence === 'thin' && <Icon name="alert" size={15} />}{chart.caveat}</p>}
        <p className="muted">Based on {count(chart.denominator)} {chart.denominator_label}{chart.time_range && `, ${chart.time_range}`}.{chart.sampled && ' Drawn from a sample.'}</p>
        {chart.suppressed_groups > 0 && !/hidden/i.test(chart.caveat ?? '') && <p className="muted">{plural(chart.suppressed_groups, 'group')} with too few records {chart.suppressed_groups === 1 ? 'is' : 'are'} hidden.</p>}
        {failed && <p className="muted">This chart could not be drawn, so its values are listed instead.</p>}
        {chart.method && !printed && <details><summary>How this was worked out</summary><p>{chart.method}</p><p className="muted">Columns used: {chart.source_columns.join(', ')}</p></details>}
      </div>
      {!printed && (
        <footer>
          {canDraw && (
            <Segmented name={`view-${chart.id}`} legend={`How to show “${title}”`} hideLegend value={view} onChange={setView}
              options={[{ value: 'chart', label: 'Chart' }, { value: 'table', label: 'Table' }]} />
          )}
          <span className="actions">
            {children}
            <button type="button" className="btn quiet small" aria-label={`Download the values of “${title}” as CSV`} onClick={() => saveText(fileName(title, 'csv'), toCsv(header, rows))}><Icon name="download" size={15} />CSV</button>
          </span>
        </footer>
      )}
    </article>
  )
}
