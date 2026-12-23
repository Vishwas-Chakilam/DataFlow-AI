import { describe, expect, it } from 'vitest'
import { findItems, policyFacts, type LibraryItem } from './library'

const item = (name: string, kind: string, note = ''): LibraryItem => ({
  id: name, name, note, saved_by: 'An analyst', saved_at: '', run_id: 'r', project_name: 'Late invoices', dataset_name: 'invoices.csv', dataset_version: 1,
  artifact: { id: name, kind, name: `${kind}.json`, node_id: 'publish', bytes: 1, sha256: '', media_type: '', created_at: '', sensitivity: 'aggregate', downloadable: true, withheld_reason: null, contains_records: false },
})
const items = [item('March model', 'bundle', 'Use for renewals'), item('Overview', 'summary')]
const names = (search: string, kind = '') => findItems(items, search, kind).map((i) => i.name)

describe('finding saved files', () => {
  it('matches every word, in any part of an entry and any case', () => {
    expect(names('RENEWALS march')).toEqual(['March model'])
    expect(names('invoices.csv')).toHaveLength(2)
    expect(names('march overview')).toEqual([])
    expect(names('  ')).toHaveLength(2)
  })
  it('filters by type together with the search', () => {
    expect(names('', 'summary')).toEqual(['Overview'])
    expect(names('march', 'summary')).toEqual([])
  })
})

describe('policy in words', () => {
  const policy = {
    version: 'policy/1', allow_profiling: true, allow_training: false, allow_model_export: true, allow_cleaned_export: false, allow_external_provider: false, allow_baseline_export: false,
    max_missing_fraction: 0.4, min_group_size: 10, min_labeled_rows: 200, min_minority_rows: 40, review_expiry_hours: 72, max_budget: { max_seconds: 1800, max_memory_mb: 2048, max_trials: 16 },
  }
  const facts = Object.fromEntries(policyFacts(policy).flatMap((g) => g.facts))
  it('says what is allowed and what is not', () => {
    expect(facts).toMatchObject({ 'Train models': 'Not allowed', Models: 'Allowed', 'Largest run': '30 min, 2,048 MB of memory, 16 training trials', 'Time to answer a review': '72 hours' })
    expect(facts['Outside planning model']).toMatch(/built-in rules/)
  })
})
