import { describe, expect, it } from 'vitest'
import { ago, bytes, decimal, duration, factValue, humanize, percent, plural } from './format'

describe('formatters', () => {
  it('never rounds a real share to none or to all', () => {
    expect(percent(1, 100_000)).toBe('<0.1%')
    expect(percent(99_999, 100_000)).toBe('>99.9%')
    expect(percent(0, 10)).toBe('0%')
    expect(percent(10, 10)).toBe('100%')
    expect(percent(1, 0)).toBe('–')
    expect(percent(6, 2535)).toBe('0.2%')
  })
  it('keeps three significant digits', () => {
    expect(decimal(0.8167959)).toBe('0.817')
    expect(decimal(2391)).toBe('2,391')
    expect(decimal(1.04e-7)).toBe('1.0e−7')
    expect(decimal(Number.NaN)).toBe('–')
  })
  it('writes durations and sizes people can read', () => {
    expect([duration(2.56), duration(59.6), duration(61), duration(3720), duration(-1)]).toEqual(['2.6 s', '1 min 00 s', '1 min 01 s', '1 h 02 min', '0 s'])
    expect([bytes(609), bytes(92139), bytes(104857600)]).toEqual(['609 B', '90 KB', '100 MB'])
  })
  it('describes the past relative to now', () => {
    const now = Date.parse('2026-01-02T12:00:00Z')
    expect(ago('2026-01-02T11:59:50Z', now)).toBe('just now')
    expect(ago('2026-01-02T11:30:00Z', now)).toBe('30 min ago')
    expect(ago('2025-12-31T12:00:00Z', now)).toBe('2 days ago')
  })
  it('turns codes and facts into words', () => {
    expect(humanize('conflicting_event_rows')).toBe('Conflicting event rows')
    expect(factValue('max_missing_fraction', 0.4)).toBe('40%')
    expect(factValue('columns', ['a', 'b'])).toBe('a, b')
    expect(factValue('x', null)).toBe('None')
    expect(plural(1, 'row')).toBe('1 row')
    expect(plural(1200, 'row')).toBe('1,200 rows')
  })
})
