import { describe, expect, it } from 'vitest'
import { EMPTY_OBJECTIVE, eventIdCandidates, fieldWarning, objectiveErrors, toContract, type Objective } from './roles'

const columns = ['event_id', 'region', 'issue_date', 'closed_date', 'late_payment']
const complete: Objective = {
  ...EMPTY_OBJECTIVE, unit: ' one invoice ', target: 'late_payment', positive: 'yes', negative: ['no'], time: 'issue_date', horizon: '90',
  known: { region: 'known', closed_date: 'not_known', late_payment: 'known' }, missCost: '3',
}

describe('column hints', () => {
  it('warns about fields that are probably filled in afterwards', () => {
    expect(fieldWarning('closed_date', 'date', 'late_payment')).toMatch(/after the outcome/)
    expect(fieldWarning('daysLate', 'integer', 'late_payment')).toMatch(/close to the outcome/)
    expect(fieldWarning('payment_terms', 'integer', 'late_payment')).toBeNull()
    expect(fieldWarning('po', 'identifier', 'late_payment')).toMatch(/IDs/)
  })
  it('suggests event IDs from type and name', () => {
    expect(eventIdCandidates(columns, { event_id: 'identifier', region: 'category' })).toEqual(['event_id'])
  })
})

describe('prediction objective', () => {
  it('sends only fields marked as known, and never the outcome', () => {
    expect(toContract(complete, columns)).toMatchObject({
      feature_columns: ['region'], positive_label: 'yes', negative_labels: ['no'], prediction_unit: 'one invoice', horizon_days: 90, cost_false_negative: 3, group_column: null,
    })
  })
  it('has no labels or costs to state for an amount', () => {
    expect(toContract({ ...complete, task: 'regression' }, columns)).toMatchObject({ positive_label: null, negative_labels: [], cost_false_negative: 1 })
  })
  it('is ready when complete, and says what is missing when not', () => {
    expect(objectiveErrors(complete, columns)).toEqual({})
    expect(Object.keys(objectiveErrors(EMPTY_OBJECTIVE, columns)).map((k) => k.split('.')[1])).toEqual(
      ['target_column', 'prediction_unit', 'prediction_time_column', 'positive_label', 'feature_columns'])
    expect(objectiveErrors({ ...complete, negative: ['YES '] }, columns)).toHaveProperty(['prediction_contract.negative_labels'])
  })
})
