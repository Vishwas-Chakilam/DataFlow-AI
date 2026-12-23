import { describe, expect, it } from 'vitest'
import type { Run } from '../../api/types'
import { errorAt, formErrors, formFromRun, missingColumns, newForm, replaceColumn, stillOn, toRequest } from './form'

const budget = { max_seconds: 900, max_memory_mb: 1536, max_trials: 8 }
const max = { max_seconds: 1800, max_memory_mb: 2048, max_trials: 16 }
const run = {
  mode: 'template', budget, skills: null, plan: { id: 'revision-1' },
  data_contract: { event_id_column: 'event_id', order_column: null, date_order: { issue_date: 'day_first' }, units: { amount: 'USD' } },
  prediction_contract: {
    task: 'binary', aggregate: 'sum', prediction_unit: 'one invoice', target_column: 'late', positive_label: 'yes', negative_labels: ['no'], prediction_time_column: 'issue_date',
    horizon_days: 90, feature_columns: ['amount', 'po_number'], group_column: null, cost_false_negative: 3, cost_false_positive: 1,
  },
} as unknown as Run
const columns = ['event_id', 'issue_date', 'amount', 'late', 'purchase_order']

describe('repeating a run on a new file', () => {
  it('sends the same setup when the columns are the same', () => {
    const request = toRequest(formFromRun(run), [...columns, 'po_number'], 'v2', 'run-1')
    expect(request).toMatchObject({ dataset_version_id: 'v2', baseline_run_id: 'run-1', plan_revision_id: 'revision-1', budget, data_contract: run.data_contract })
    expect(request.prediction_contract).toEqual({ ...run.prediction_contract, feature_columns: ['amount', 'po_number'] })
  })
  it('keeps skills excluded that the earlier run was not allowed to read', () => {
    const picked = { ...run, mode: 'luna', skills: ['s1'] } as Run
    expect(toRequest(formFromRun(picked), columns, 'v2', null).skills).toEqual(['s1'])
    expect(toRequest(formFromRun({ ...picked, skills: [] }), columns, 'v2', null).skills).toEqual([])
    expect(toRequest(formFromRun({ ...picked, skills: null }), columns, 'v2', null).skills).toBeNull()
    expect([stillOn(['s1', 'gone'], ['s1', 's2']), stillOn(null, ['s1'])]).toEqual([['s1'], null])
  })
  it('flags a renamed column and applies the replacement everywhere', () => {
    const form = formFromRun(run)
    expect(missingColumns(form, columns)).toEqual([{ column: 'po_number', uses: ['known field'] }])
    const fixed = replaceColumn(form, 'po_number', 'purchase_order')
    expect(missingColumns(fixed, columns)).toEqual([])
    expect(toRequest(fixed, columns, 'v2', null).prediction_contract?.feature_columns).toEqual(['amount', 'purchase_order'])
    expect(replaceColumn(form, 'issue_date', null)).toMatchObject({ dateOrder: {}, objective: { time: '' } })
  })
  it('names every use of a missing column', () => {
    expect(missingColumns(formFromRun(run), ['event_id', 'amount', 'late', 'po_number'])).toEqual([{ column: 'issue_date', uses: ['day and month order', 'prediction time'] }])
  })
})

describe('new run', () => {
  it('lets Luna use every skill unless some were picked, and none for a published workflow', () => {
    expect(toRequest(newForm(budget), columns, 'v1', null).skills).toBeNull()
    expect(toRequest({ ...newForm(budget), skills: ['s1'] }, columns, 'v1', null).skills).toEqual(['s1'])
    expect(toRequest({ ...newForm(budget, 'revision-1'), skills: ['s1'] }, columns, 'v1', null).skills).toBeNull()
  })
  it('needs no setup for a description', () => {
    const form = newForm(budget)
    expect(formErrors(form, columns, max)).toEqual({})
    expect(toRequest(form, columns, 'v1', null)).toMatchObject({ prediction_contract: null, plan_revision_id: null, data_contract: { event_id_column: null } })
  })
  it('checks limits against the policy', () => {
    const form = { ...newForm(budget), limits: { minutes: '31', memory: '', trials: '1.5' } }
    expect(Object.keys(formErrors(form, columns, max))).toEqual(['budget.max_seconds', 'budget.max_memory_mb', 'budget.max_trials'])
  })
  it('puts errors inside a list on the list', () => {
    expect(errorAt({ 'prediction_contract.feature_columns.3': 'No.' }, 'prediction_contract.feature_columns')).toBe('No.')
    expect(errorAt({ 'prediction_contract.target': 'No.' }, 'prediction_contract.feature_columns')).toBeUndefined()
  })
})
