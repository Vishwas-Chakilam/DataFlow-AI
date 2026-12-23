import { describe, expect, it } from 'vitest'
import { csvCell, fileName, toCsv } from './csv'

describe('csv', () => {
  it('defuses text a spreadsheet would run as a formula', () => {
    for (const text of ['=1+1', '+1', '-2+3', '@SUM(A1)', '\t=1', '\r=1', '  =1']) expect(csvCell(text).replace(/^"/, '')).toMatch(/^'/)
  })
  it('keeps numbers as numbers, including negative ones', () => {
    expect(csvCell(-3.5)).toBe('-3.5')
  })
  it('quotes separators, quotes and line breaks', () => {
    expect(csvCell('a,"b"')).toBe('"a,""b"""')
    expect(csvCell('=a,b')).toBe('"\'=a,b"')
  })
  it('writes empty cells for missing values', () => {
    expect(toCsv(['x', 'y'], [['a', null], ['b', 0]])).toBe('x,y\r\na,\r\nb,0\r\n')
  })
  it('makes safe file names', () => {
    expect(fileName('../../Amount by “région”?', 'csv')).toBe('amount-by-région.csv')
    expect(fileName('???', 'csv')).toBe('chart.csv')
  })
})
