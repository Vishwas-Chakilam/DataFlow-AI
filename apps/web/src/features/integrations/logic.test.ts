import { describe, expect, it } from 'vitest'
import type { CatalogTable, Firing, Schedule, Trigger } from '../../api/types'
import { checkMinutes, findTables, firingWord, isLocal, scheduleWord, splitServer, triggerWord, workWord } from './logic'

const schedule = (s: Partial<Schedule>): Schedule => ({ every: 'day', minute: 0, hour: 0, weekday: 1, cron: null, time_zone: 'UTC', ...s })
const trigger = (t: Partial<Trigger>) => ({ kind: 'schedule', schedule: null, has_token: false, data_name: 'orders', setup_run_id: null, workflow_name: null, workflow_revision: null, ...t }) as Trigger

describe('servers', () => {
  it('reads what people paste', () => {
    expect(splitServer(' DB.example.test ')).toEqual({ host: 'db.example.test' })
    expect(splitServer('db.example.test:5433')).toEqual({ host: 'db.example.test', port: 5433 })
    expect(splitServer('https://api.example.test/v1?x=1')).toEqual({ host: 'api.example.test' })
    expect(splitServer('postgresql://me:pw@db.example.test:5432/shop')).toEqual({ host: 'db.example.test', port: 5432 })
    expect(splitServer('[2001:db8::5]:5432')).toEqual({ host: '2001:db8::5', port: 5432 })
  })
  it('knows addresses that would mean the container itself', () => {
    expect(['localhost', '127.0.0.1', '::1'].every(isLocal)).toBe(true)
    expect(isLocal('host.docker.internal')).toBe(false)
  })
})

describe('words', () => {
  it('says when', () => {
    expect(scheduleWord(schedule({ hour: 6, minute: 5 }))).toBe('Every day at 06:05 (UTC)')
    expect(scheduleWord(schedule({ every: 'week', weekday: 0, time_zone: 'America/New_York' }))).toBe('Every Sunday at 00:00 (America/New York)')
    expect(scheduleWord(schedule({ every: 'cron', cron: '0 9 1 * *' }))).toBe('By the rule 0 9 1 * * (UTC)')
    expect(triggerWord(trigger({ kind: 'arrival', schedule: schedule({ every: 'cron', cron: '*/30 * * * *' }) }))).toBe('When there is new data, looked for every 30 minutes')
    expect(triggerWord(trigger({ kind: 'arrival' }))).toBe('When a new version of the file arrives')
    expect(triggerWord(trigger({ kind: 'api' }))).toContain('no token')
    expect(checkMinutes(null)).toBe(60)
  })
  it('says what', () => {
    expect(workWord(trigger({ setup_run_id: 'r' }))).toBe('Repeats the analysis of orders')
    expect(workWord(trigger({}))).toBe('Imports orders, without an analysis')
    expect(workWord(trigger({ workflow_name: 'Late payers', workflow_revision: 2, data_name: null }))).toBe('Runs the workflow Late payers, revision 2, on its data')
  })
  it('sums up checks that found nothing', () => {
    expect(firingWord({ cause: 'arrival', repeats: 4, reason: 'There was no new data.' } as Firing)).toBe('Looked for new data. 4 checks. There was no new data.')
    expect(firingWord({ cause: 'manual', repeats: 1, reason: null } as Firing)).toBe('Started by a person')
  })
})

it('finds tables by any part of their name', () => {
  const tables = [{ schema_name: 'sales', table: 'orders' }, { schema_name: 'hr', table: 'orders_old' }] as CatalogTable[]
  expect(findTables(tables, 'ORD sales')).toEqual([tables[0]])
  expect(findTables(tables, '')).toHaveLength(2)
})
