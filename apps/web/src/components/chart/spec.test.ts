import { expressionInterpreter } from 'vega-interpreter'
import { parse, View } from 'vega'
import { compile } from 'vega-lite'
import { describe, expect, it } from 'vitest'
import type { ChartSpec } from '../../api/types'
import { chartSpec, chartTable, describeMark, drawable, marks, middleHalf, periodName } from './spec'

const chart = (over: Partial<ChartSpec>): ChartSpec => ({
  id: 'c', kind: 'bar', title: 't', question: 'q', score: 1, evidence: 'good', denominator: 10, denominator_label: 'records', sampled: false, suppressed_groups: 0, source_columns: [],
  x: { field: 'region', label: 'Region', type: 'nominal' }, y: { field: 'amount', label: 'Median amount', unit: 'USD', type: 'quantitative' },
  rows: [{ x: 'Other', y: 90, n: 9 }, { x: 'East', y: 20, n: 5 }, { x: 'West', y: null, n: 2 }], ...over,
})

const HOSTILE = '"];alert(1)//{signal:"x"}'
const kinds: ChartSpec[] = [
  chart({ x: { field: HOSTILE, label: HOSTILE, type: 'nominal' }, y: { field: HOSTILE, label: HOSTILE, unit: HOSTILE, type: 'quantitative' }, rows: [{ x: HOSTILE, y: 3, n: 3 }, { x: 'b', y: 1, n: 1 }] }),
  chart({ kind: 'histogram', rows: [{ x: 0, x2: 1, y: 10, n: 10 }, { x: 1, x2: 2, y: 30, n: 30 }] }),
  chart({ kind: 'line', rows: [{ x: '2025-01-01', y: 1, n: 5 }, { x: '2025-02-01', y: 2, n: 6 }] }),
  chart({ kind: 'line', series_label: HOSTILE, rows: [HOSTILE, 'b'].flatMap((series) => ['2025-01-01', '2025-02-01', '2025-03-01'].map((x, i) => ({ x, series, y: i, n: 5 }))) }),
  chart({ kind: 'heatmap', series_label: 'Compared with', rows: [{ x: 'a', series: HOSTILE, y: 0.4, n: 5 }, { x: 'c', series: HOSTILE, y: -0.9, n: 5 }] }),
]

describe('chart specs', () => {
  it('compile and draw without evaluating strings', async () => {
    for (const c of kinds) {
      const spec = compile(chartSpec(c, 400)).spec
      const view = new View(parse(spec, undefined, { ast: true }), { expr: expressionInterpreter, renderer: 'none' })
      await view.runAsync()
      expect(await view.toSVG()).toContain('<svg')
      view.finalize()
    }
  })

  it('draws histogram bars up from zero, in proportion', async () => {
    const view = new View(parse(compile(chartSpec(kinds[1]!, 400)).spec, undefined, { ast: true }), { expr: expressionInterpreter, renderer: 'none' })
    await view.runAsync()
    const bars = (view.scenegraph() as unknown as { root: { items: { items: { name?: string; items: { height: number }[] }[] }[] } }).root.items[0]!.items.find((m) => m.name === 'marks')!.items
    expect(bars[0]!.height).toBeGreaterThan(20)
    expect(bars[1]!.height / bars[0]!.height).toBeCloseTo(3, 1)
    view.finalize()
  })

  it('never put text from the data into an expression or a URL', () => {
    for (const c of kinds) {
      const walk = (value: unknown, key: string): void => {
        if (typeof value === 'string' && ['signal', 'expr', 'update', 'test', 'url', 'as', 'field'].includes(key)) expect(value).not.toContain('alert')
        else if (Array.isArray(value)) value.forEach((v) => walk(v, key))
        else if (value && typeof value === 'object') Object.entries(value).forEach(([k, v]) => k !== 'values' && walk(v, k))
      }
      walk(compile(chartSpec(c, 400)).spec, '')
      expect(JSON.stringify(chartSpec(c, 400))).not.toContain('"url"')
    }
  })

  it('leaves hidden values out of the marks but keeps them in the table', () => {
    expect(marks(chart({})).map((m) => m.x)).toEqual(['Other', 'East'])
    expect(chartTable(chart({})).rows).toHaveLength(3)
  })

  it('highlights the largest named bar, not the leftover group', () => {
    expect(marks(chart({})).find((m) => m.finding === 'yes')?.x).toBe('East')
  })

  it('finds the bins with the middle half', () => {
    expect([...middleHalf([10, 40, 40, 10].map((y, i) => ({ x: i, x2: i + 1, y, n: y })))]).toEqual([1, 2])
  })

  it('shows a table when a form is not supported', () => {
    expect(drawable(chart({ rows: [] }))).toBe(false)
    expect(drawable(chart({ kind: 'line', rows: [{ x: 'soon', y: 1, n: 1 }] }))).toBe(false)
    expect(drawable(chart({ rows: [{ x: 'a', y: 1, n: 1, series: 's' }] }))).toBe(false)
  })

  it('names units and counts', () => {
    expect(chartTable(chart({})).header).toEqual(['Region', 'Median amount (USD)', 'Records'])
    expect(describeMark(chart({}), 1)).toEqual(['East', 'Median amount: 20 USD, from 5 records'])
    expect(describeMark(chart({}), 2)).toBeNull()
  })

  it('breaks a line where a period is hidden and marks periods that are not complete', () => {
    const line = chart({ kind: 'line', x: { field: 'd', label: 'Month', type: 'temporal' }, rows: [
      { x: '2025-01-01', y: 1, n: 5 }, { x: '2025-02-01', y: null, n: 0 }, { x: '2025-03-01', y: 3, n: 6, note: 'partial' }] })
    expect(marks(line).map((m) => [m.part, m.partial])).toEqual([[0, 'no'], [1, 'yes']])
    expect(describeMark(line, 2)?.[0]).toBe('Mar 2025, not complete')
  })

  it('draws up to four lines and lists more than that', () => {
    const lines = (n: number) => chart({ kind: 'line', rows: Array.from({ length: n }, (_, i) => ({ x: '2025-01-01', series: `s${i}`, y: i + 1, n: 5 })) })
    expect(drawable(lines(4))).toBe(true)
    expect(drawable(lines(5))).toBe(false)
  })

  it('names periods as people do', () => {
    const name = (label: string) => periodName(chart({ kind: 'line', x: { field: 'd', label, type: 'temporal' } }), '2025-04-07')
    expect(['Year', 'Quarter', 'Month', 'Week', 'Day'].map(name)).toEqual(['2025', 'Q2 2025', 'Apr 2025', 'Week of 7 Apr 2025', '7 Apr 2025'])
  })

  it('shortens large numbers on the axis at every size', async () => {
    const view = new View(parse(compile(chartSpec(chart({ rows: [{ x: 'a', y: 4e9, n: 9 }, { x: 'b', y: -2e6, n: 9 }] }), 500)).spec, undefined, { ast: true }), { expr: expressionInterpreter, renderer: 'none' })
    await view.runAsync()
    const svg = await view.toSVG()
    expect(svg).toMatch(/>\dB</)
    expect(svg).toContain('−2M')
    view.finalize()
  })
})
