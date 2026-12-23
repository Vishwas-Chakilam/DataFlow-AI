import { describe, expect, it } from 'vitest'
import type { Artifact, ModelView, NodeView, Run } from '../../api/types'
import { change, difference, exact, exactChange, howToUse, metricKey, modelRows, points, scores, sortFiles, sumOf, tabFor, totalsAgree, whyMissing } from './logic'

describe('exact decimals', () => {
  it('keep every digit of a total larger than a float can hold', () => {
    expect(exact('90071992547409931.07')).toBe('90,071,992,547,409,931.07')
    expect(exact('-1234.5')).toBe('−1,234.50')
    expect(exact('82875')).toBe('82,875')
    expect(exact('n/a')).toBe('n/a')
  })
  it('subtract without rounding', () => {
    expect(difference('0.1', '0.3')).toBe('0.2')
    expect(difference('90071992547409931.07', '90071992547409931.08')).toBe('0.01')
    expect(difference('5', '-0.25')).toBe('-5.25')
    expect(difference('x', '1')).toBeNull()
  })
  it('reconcile a control total, or say nothing when parts are withheld', () => {
    const amount = { source: '5856134.28', merged: '218725.48', held_back: '929903.31', analyzed: '4707505.49' }
    expect(totalsAgree(amount)).toBe(true)
    expect(totalsAgree({ ...amount, analyzed: '4707505.48' })).toBe(false)
    expect(totalsAgree({ ...amount, source: null })).toBeNull()
    expect(totalsAgree({ source: '0', merged: '0', held_back: '0', analyzed: '0' })).toBe(true)
  })
})

describe('changes', () => {
  it('read as a signed step with its share', () => {
    expect(change(2391, 2600)).toBe('+209 (+8.7%)')
    expect(change(18, 0)).toBe('−18 (−100%)')
    expect(change(0, 6)).toBe('+6')
    expect(change(4, 4)).toBe('No change')
    expect(exactChange('100', '90.5')).toBe('−9.50 (−9.5%)')
    expect(exactChange('100', null)).toBe('–')
    expect(exactChange('0', '3')).toBe('+3')
    expect(points(0.07, 0.112)).toBe('+4.2 points')
  })
})

const model = (over: Partial<ModelView>) => ({
  outcome: 'qualified', outcome_reason: '', metric: 'PR-AUC', metric_direction: 'higher', holdout_metrics: { pr_auc: 0.817 }, baseline_holdout_metrics: { pr_auc: 0.444 },
  holdout_interval: [0.748, 0.871], train_rows: 1464, holdout_rows: 464, gap_rows: 385, unlabeled_rows: 78, unresolved_rows: 0, unusable_rows: 0, ...over,
}) as ModelView

describe('models', () => {
  it('find the score behind the metric name', () => {
    expect(metricKey('PR-AUC')).toBe('pr_auc')
    expect(scores(model({}))).toMatchObject({ model: 0.817, baseline: 0.444, interval: [0.748, 0.871], higher: true })
    expect(scores(model({ metric: null }))).toBeNull()
    expect(scores(model({ holdout_metrics: {} }))).toBeNull()
  })
  it('account for every row', () => expect(sumOf(modelRows(model({})))).toBe(2391))
})

const run = (status: Run['status'], nodes: Partial<NodeView>[]) => ({ status, nodes }) as Run

describe('a missing result', () => {
  it('is explained by its stage', () => {
    expect(whyMissing(run('running', []), ['train']).title).toBe('Not ready yet')
    expect(whyMissing(run('running', [{ kind: 'train', state: 'active' }]), ['train']).text).toContain('working now')
    expect(whyMissing(run('completed', []), ['train']).title).toBe('Not part of this plan')
    expect(whyMissing(run('completed_partial', [{ kind: 'train', state: 'failed', reason: 'Policy.' }]), ['train']).text).toBe('Policy.')
    expect(whyMissing(run('cancelled', [{ kind: 'train', state: 'cancelled' }]), ['train']).title).toBe('The run was stopped first')
    expect(whyMissing(run('completed', [{ kind: 'train', state: 'completed' }]), ['train']).title).toBe('No longer available')
  })
})

it('puts the model first and keeps working files apart', () => {
  const files = ['table', 'summary', 'bundle', 'row_map', 'cleaned_csv'].map((kind) => ({ kind }) as Artifact)
  const { offered, internal } = sortFiles(files)
  expect(offered.map((f) => f.kind)).toEqual(['bundle', 'cleaned_csv', 'summary'])
  expect(internal).toHaveLength(2)
})

it('shows the same steps as the README in the download', () => {
  expect(howToUse('windows', false)).toContain('.venv\\Scripts\\python predict.py --check\n.venv\\Scripts\\python predict.py input.csv -o predictions.csv')
  expect(howToUse('unix', true)).toMatch(/predict\.py -o predictions\.csv$/)
  expect(howToUse('notebook', true)).not.toContain('input.csv')
})

it('sends a finding to the tab that explains it', () => {
  expect(tabFor('explore')).toBe('insights')
  expect(tabFor(undefined)).toBe('overview')
})
