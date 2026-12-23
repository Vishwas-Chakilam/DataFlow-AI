import { useEffect, useRef, useState } from 'react'
import type { ModelView } from '../../api/types'
import { calendarDay, decimal, month } from '../../components/format'
import { Table } from '../../components/Table'
import { More } from '../results/parts'
import { axis } from './logic'

type Point = NonNullable<ModelView['history']>[number]
const [HEIGHT, TOP, BOTTOM, LEFT, RIGHT] = [240, 12, 26, 56, 14]
const SHOWN = 90 // past periods drawn; the table has them all

/** Past values, then what the model expects, with the range it considers likely. */
export function ForecastChart({ past, ahead, period, unit }: { past: Point[]; ahead: Point[]; period: string; unit: string | null }) {
  const box = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  const [at, setAt] = useState<number | null>(null)
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => { if (entry) setWidth(Math.floor(entry.contentRect.width)) })
    observer.observe(box.current!)
    return () => observer.disconnect()
  }, [])

  const before = past.slice(-SHOWN)
  const points = [...before, ...ahead]
  const label = (p: Point) => (period === 'month' ? month(p.start) : calendarDay(p.start))
  const amount = (v: number) => (unit ? `${decimal(v)} ${unit}` : decimal(v))
  const scale = axis(points.flatMap((p) => [p.value, p.low ?? p.value, p.high ?? p.value]))
  const x = (i: number) => LEFT + (points.length > 1 ? (i / (points.length - 1)) * (width - LEFT - RIGHT) : 0)
  const y = (v: number) => TOP + (1 - (v - scale.low) / (scale.high - scale.low)) * (HEIGHT - TOP - BOTTOM)
  const line = (list: Point[], first: number) => list.map((p, i) => `${i ? 'L' : 'M'}${x(first + i).toFixed(1)},${y(p.value).toFixed(1)}`).join('')
  const start = Math.max(before.length - 1, 0)
  const joined = before.length ? [before[before.length - 1]!, ...ahead] : ahead // no gap between the two lines
  const ranged = ahead.filter((p) => typeof p.low === 'number' && typeof p.high === 'number')
  const band = ranged.length === ahead.length && ahead.length > 1
    ? `${ahead.map((p, i) => `${i ? 'L' : 'M'}${x(before.length + i)},${y(p.high!)}`).join('')}${ahead.toReversed().map((p, i) => `L${x(points.length - 1 - i)},${y(p.low!)}`).join('')}Z` : null
  const chosen = at === null ? undefined : points[at]
  const move = (clientX: number) => {
    const left = box.current!.getBoundingClientRect().left
    const share = (clientX - left - LEFT) / Math.max(1, width - LEFT - RIGHT)
    setAt(Math.min(points.length - 1, Math.max(0, Math.round(share * (points.length - 1)))))
  }
  const last = ahead[ahead.length - 1]
  return (
    <figure className="forecast">
      <ul className="forecast-key">
        {before.length > 0 && <li><i className="key-past" />What happened</li>}
        <li><i className="key-ahead" />Forecast</li>
        {band && <li><i className="key-range" />Likely range</li>}
      </ul>
      <div className="plot" ref={box} tabIndex={0} role="img"
        aria-label={`Forecast for ${ahead.length} ${period}s${last ? `, reaching ${amount(last.value)} in the last one` : ''}. Use the arrow keys to read each value, or open the table below.`}
        onPointerMove={(e) => move(e.clientX)} onPointerLeave={() => setAt(null)} onBlur={() => setAt(null)}
        onKeyDown={(e) => {
          const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key]
          if (step) { e.preventDefault(); setAt(Math.min(points.length - 1, Math.max(0, (at ?? before.length - (step > 0 ? 1 : 0)) + step))) }
        }}>
        {width > 0 && (
          <svg width={width} height={HEIGHT} aria-hidden="true">
            {scale.ticks.map((t) => <g key={t}><line x1={LEFT} x2={width - RIGHT} y1={y(t)} y2={y(t)} className="grid" /><text x={LEFT - 8} y={y(t) + 4} textAnchor="end">{decimal(t)}</text></g>)}
            {points[0] && <text x={LEFT} y={HEIGHT - 6}>{label(points[0])}</text>}
            {points.length > 1 && <text x={width - RIGHT} y={HEIGHT - 6} textAnchor="end">{label(points[points.length - 1]!)}</text>}
            {band && <path d={band} className="range" />}
            <path d={line(before, 0)} className="past" />
            <path d={line(joined, before.length ? start : 0)} className="ahead" />
            {chosen && at !== null && <><line x1={x(at)} x2={x(at)} y1={TOP} y2={HEIGHT - BOTTOM} className="cursor" /><circle cx={x(at)} cy={y(chosen.value)} r={5} className={at < before.length ? 'dot past-dot' : 'dot ahead-dot'} /></>}
          </svg>
        )}
        {chosen && at !== null && (
          <div className="plot-tip" role="status" style={{ top: HEIGHT / 2, ...(x(at) > width / 2 ? { right: width - x(at) + 12 } : { left: x(at) + 12 }) }}>
            <strong>{amount(chosen.value)}</strong><span>{label(chosen)}{at >= before.length ? ', forecast' : ''}</span>
            {typeof chosen.low === 'number' && typeof chosen.high === 'number' && <span>Likely {decimal(chosen.low)} to {amount(chosen.high)}</span>}
          </div>
        )}
      </div>
      {past.length === 0 && <p className="hint">Past values are left out because some of them rest on very few records.</p>}
      <More title="See the forecast as a table">
        <Table caption="Forecast" rows={ahead} rowKey={(p) => p.start} columns={[
          { key: 'start', label: `${period === 'day' ? 'Day' : period === 'week' ? 'Week starting' : 'Month'}`, render: label },
          { key: 'value', label: 'Forecast', numeric: true, render: (p) => amount(p.value) },
          { key: 'range', label: 'Likely range', numeric: true, render: (p) => (typeof p.low === 'number' && typeof p.high === 'number' ? `${decimal(p.low)} to ${decimal(p.high)}` : '–') },
        ]} />
      </More>
    </figure>
  )
}
