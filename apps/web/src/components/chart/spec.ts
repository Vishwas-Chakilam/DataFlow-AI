import type { TopLevelSpec } from 'vega-lite'
import type { ChartRow, ChartSpec } from '../../api/types'
import { calendarDay, compact, decimal, month, precise } from '../format'

const INK = '#0a0a0a'
const MARK = '#b4b4b9'
const GRID = '#ececed'
const TEXT = '#6b6b6d'
/** Up to four groups, in this order. Neighbours stay apart for colour-blind readers; the legend and the table name them too. */
export const SERIES = ['#257de0', '#f47230', '#00b894', '#f2a600']
/** One fixed expression: no text from the data ever reaches it. */
const SHORT_NUMBER = ([[1e12, 'T'], [1e9, 'B'], [1e6, 'M'], [1e3, 'K']] as const)
  .reduceRight<string>((rest, [size, letter]) => `abs(datum.value) >= ${size} ? format(datum.value / ${size}, '~r') + '${letter}' : ${rest}`, "format(datum.value, '~r')")
/** Rank correlation: two hues around a neutral middle. */
const DIVERGING = ['#c94a1a', '#f0f0f2', '#1a5fe0']

const CONFIG = {
  background: 'transparent',
  font: 'Geist Variable, system-ui, sans-serif',
  view: { stroke: null },
  // Generated descriptions would copy axis titles into expressions. The container is labelled and every chart has a table.
  mark: { aria: false },
  axis: {
    labelColor: TEXT, titleColor: TEXT, labelFontSize: 12, titleFontSize: 12, titleFontWeight: 400, titlePadding: 10, labelPadding: 6,
    domainColor: '#d9d9dc', gridColor: GRID, ticks: false, labelLimit: 150, titleLimit: 320,
  },
} as const

/** Rows the marks are drawn from. Field names are ours; nothing from the data becomes a field, an expression or a URL. */
export interface Mark { i: number; x: string | number; x2?: number; y: number; row?: string; finding: 'yes' | 'no'; part: number; partial: 'yes' | 'no'; text: string; at: number }

/** Bins that together hold the middle half of the records. */
export function middleHalf(rows: ChartRow[]): Set<number> {
  const total = rows.reduce((sum, r) => sum + (r.y ?? 0), 0)
  const bins = new Set<number>()
  let before = 0
  rows.forEach((r, i) => {
    const after = before + (r.y ?? 0)
    if (after > 0.25 * total && before < 0.75 * total && after > before) bins.add(i)
    before = after
  })
  return bins
}

/** The mark the finding is about: the largest named bar, the middle half, or the end of a line. */
function findings(chart: ChartSpec): Set<number> {
  if (chart.kind === 'histogram') return middleHalf(chart.rows)
  if (chart.kind === 'line') return new Set([chart.rows.length - 1])
  let best = -1
  chart.rows.forEach((r, i) => {
    if (r.y !== null && r.note !== 'rest' && r.x !== 'Other' && Math.abs(r.y) > Math.abs(chart.rows[best]?.y ?? 0)) best = i
  })
  return new Set([best])
}

export function marks(chart: ChartSpec): Mark[] {
  const found = findings(chart)
  let part = 0 // a hidden period ends one piece of the line, so nothing is drawn across it
  return chart.rows.flatMap((r, i) => (r.y === null ? (part += 1, []) : [{
    i, y: r.y, part, partial: r.note === 'partial' ? 'yes' as const : 'no' as const, text: compact(r.y), at: Math.max(0, r.y), finding: found.has(i) ? 'yes' as const : 'no' as const,
    x: chart.kind === 'line' ? Date.parse(String(r.x)) : r.x,
    ...(typeof r.x2 === 'number' && { x2: r.x2 }), ...(typeof r.series === 'string' && { row: r.series }),
  }]))
}

/** Only these forms are drawn. Anything else is shown as its table. */
export const drawable = (chart: ChartSpec) => {
  const rows = marks(chart)
  if (rows.length === 0) return false
  if (chart.kind === 'heatmap') return rows.length > 1 && rows.every((r) => r.row !== undefined)
  const named = new Set(rows.map((r) => r.row))
  if (chart.kind === 'line' && named.size > 1) return named.size <= SERIES.length && rows.every((r) => r.row !== undefined && Number.isFinite(r.x))
  if (rows.some((r) => r.row !== undefined)) return false
  return chart.kind !== 'line' || rows.every((r) => Number.isFinite(r.x))
}

const step = (chart: ChartSpec) => chart.x.label.toLowerCase()

/** A period as people name it: "Mar 2025", "Q1 2025", "Week of 3 Mar 2025". */
export function periodName(chart: ChartSpec, iso: string): string {
  const day = new Date(iso)
  if (Number.isNaN(day.getTime())) return iso
  switch (step(chart)) {
    case 'year': return String(day.getUTCFullYear())
    case 'quarter': return `Q${Math.floor(day.getUTCMonth() / 3) + 1} ${day.getUTCFullYear()}`
    case 'week': return `Week of ${calendarDay(iso)}`
    case 'day': return calendarDay(iso)
    default: return month(iso)
  }
}

export const axisTitle = (axis: ChartSpec['x']) => (axis.unit ? `${axis.label} (${axis.unit})` : axis.label)

export function chartSpec(chart: ChartSpec, width: number): TopLevelSpec {
  const base = { $schema: 'https://vega.github.io/schema/vega-lite/v6.json', data: { values: marks(chart) }, config: CONFIG, width: Math.max(80, width), autosize: { type: 'fit' as const, contains: 'padding' as const } }
  const tone = { field: 'finding', type: 'nominal' as const, legend: null, scale: { domain: ['no', 'yes'], range: [MARK, INK] } }
  const tooltip = { content: 'data' as const }

  if (chart.kind === 'histogram') {
    return {
      ...base, height: 230,
      mark: { type: 'bar', tooltip, x2Offset: -1.5, cornerRadiusTopLeft: 3, cornerRadiusTopRight: 3 },
      encoding: {
        x: { field: 'x', type: 'quantitative', title: axisTitle(chart.x), scale: { zero: false, nice: false }, axis: { grid: false, tickCount: 6, labelExpr: SHORT_NUMBER, labelOverlap: true } },
        x2: { field: 'x2' },
        y: { field: 'y', type: 'quantitative', title: axisTitle(chart.y), axis: { domain: false, tickCount: 4, labelExpr: SHORT_NUMBER } },
        y2: { datum: 0 }, // without a floor, a mark with four measured sides is drawn as a floating cap
        color: tone,
      },
    }
  }
  if (chart.kind === 'line') {
    const x = { field: 'x', type: 'temporal' as const, title: null, scale: { type: 'utc' as const }, axis: { grid: false, format: { year: '%Y', day: '%d %b', week: '%d %b' }[step(chart)] ?? '%b %Y', tickCount: Math.max(2, Math.min(6, Math.floor(width / 100))), labelOverlap: true } }
    const y = { field: 'y', type: 'quantitative' as const, title: axisTitle(chart.y), axis: { domain: false, tickCount: 4, labelExpr: SHORT_NUMBER } }
    const detail = { field: 'part', type: 'nominal' as const }
    const all = marks(chart)
    const names = [...new Set(all.map((m) => m.row))].filter((n) => n !== undefined)
    const line = { type: 'line' as const, strokeWidth: 2, strokeJoin: 'round' as const, strokeCap: 'round' as const }
    const target = { mark: { type: 'point' as const, filled: true, size: 260, opacity: 0, tooltip }, encoding: { x, y } }
    if (names.length > 1) {
      const color = { field: 'row', type: 'nominal' as const, scale: { domain: names, range: SERIES }, legend: { title: null, orient: 'top' as const, symbolType: 'stroke' as const, symbolStrokeWidth: 3, labelFontSize: 12, labelColor: INK, labelLimit: 160, columns: width < 420 ? 2 : 4 } }
      return {
        ...base, height: 250,
        layer: [
          { mark: line, encoding: { x, y, color, detail } },
          { mark: { type: 'point', filled: true, size: 26, opacity: 1 }, encoding: { x, y, color } },
          target,
        ],
      }
    }
    // The end of the line, points with nothing to join them to, and periods the data covers only in part (hollow).
    const alone = all.filter((m, i) => m.partial === 'yes' || i === all.length - 1 || (all[i - 1]?.part !== m.part && all[i + 1]?.part !== m.part))
    return {
      ...base, height: 230,
      layer: [
        { mark: { ...line, color: INK }, encoding: { x, y, detail } },
        target,
        { data: { values: alone }, mark: { type: 'point', filled: true, size: 70, opacity: 1, strokeWidth: 2, tooltip }, encoding: { x, y,
          fill: { field: 'partial', type: 'nominal', legend: null, scale: { domain: ['no', 'yes'], range: [INK, '#fff'] } }, stroke: { field: 'partial', type: 'nominal', legend: null, scale: { domain: ['no', 'yes'], range: ['#fff', INK] } } } },
      ],
    }
  }
  if (chart.kind === 'heatmap') {
    const x = { field: 'x', type: 'nominal' as const, sort: null, title: null, axis: { grid: false, domain: false, labelAngle: -35 } }
    const y = { field: 'row', type: 'nominal' as const, sort: null, title: null, axis: { grid: false, domain: false } }
    const rows = new Set(chart.rows.map((r) => r.series)).size
    return {
      ...base, height: 70 + rows * 36,
      layer: [
        { mark: { type: 'rect', stroke: '#fff', strokeWidth: 2, cornerRadius: 4, tooltip }, encoding: { x, y, color: { field: 'y', type: 'quantitative', legend: null, scale: { domain: [-1, 0, 1], range: DIVERGING, interpolate: 'lab' } } } },
        { mark: { type: 'text', fontSize: 12, tooltip }, encoding: { x, y, text: { field: 'y', type: 'quantitative', format: '.2f' }, color: { field: 'y', type: 'quantitative', legend: null, scale: { type: 'threshold', domain: [-0.7, 0.7], range: ['#fff', INK, '#fff'] } } } },
      ],
      resolve: { scale: { color: 'independent' } },
    }
  }
  const values = { field: 'y', type: 'quantitative' as const }
  const sizes = marks(chart).map((m) => m.y)
  const [low, high] = [Math.min(0, ...sizes), Math.max(0, ...sizes)]
  const scale = { domain: [low, high + 0.16 * (high - low || 1)], nice: false } // room for the figure after the longest bar
  const names = { field: 'x', type: 'nominal' as const, sort: null, title: null, axis: { grid: false, domain: false, ticks: false } }
  return {
    ...base, height: 48 + chart.rows.length * 32,
    layer: [
      { mark: { type: 'bar', height: 16, cornerRadiusEnd: 4, tooltip }, encoding: { y: names, x: { ...values, scale, title: axisTitle(chart.y), axis: { domain: false, tickCount: 4, labelExpr: SHORT_NUMBER } }, color: tone } },
      { mark: { type: 'text', align: 'left', dx: 6, fontSize: 12, color: INK, tooltip }, encoding: { y: names, x: { field: 'at', type: 'quantitative', scale }, text: { field: 'text', type: 'nominal' } } },
    ],
  }
}

/** One table for every chart: what each mark stands for, with the number of records behind it. */
export function chartTable(chart: ChartSpec): { header: string[]; rows: (string | number | null)[][] } {
  const value = axisTitle(chart.y)
  if (chart.kind === 'histogram') {
    return { header: [`${axisTitle(chart.x)}, from`, 'to', value], rows: chart.rows.map((r) => [r.x, r.x2 ?? null, r.y]) }
  }
  const header = [axisTitle(chart.x), ...(chart.rows.some((r) => r.series) ? [chart.series_label ?? 'Series'] : []), value]
  const counts = chart.rows.some((r) => r.n !== r.y)
  return {
    header: counts ? [...header, 'Records'] : header,
    rows: chart.rows.map((r) => [chart.kind === 'line' ? periodName(chart, String(r.x)) : r.x, ...(header.length === 3 ? [r.series ?? null] : []), r.y, ...(counts ? [r.n] : [])]),
  }
}

/** Two short lines for the mark under the pointer. */
export function describeMark(chart: ChartSpec, index: number): [string, string] | null {
  const row = chart.rows[index]
  if (!row || row.y === null) return null
  const unit = chart.y.unit === '%' ? '%' : chart.y.unit ? ` ${chart.y.unit}` : ''
  const name = chart.kind === 'histogram' ? `${precise(Number(row.x))} to ${precise(row.x2 ?? 0)}${chart.x.unit ? ` ${chart.x.unit}` : ''}`
    : chart.kind === 'line' ? [periodName(chart, String(row.x)), row.series, row.note === 'partial' && 'not complete'].filter(Boolean).join(', ')
      : row.series ? `${row.x} and ${row.series}` : String(row.x)
  const records = row.n === row.y ? '' : `, from ${decimal(row.n)} records`
  return [name, `${chart.y.label}: ${precise(row.y)}${unit}${records}`]
}
