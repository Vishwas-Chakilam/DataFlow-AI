import { describe, expect, it } from 'vitest'
import { changedRules, draftOf, policyOf } from './rules'

const policy = {
  version: 'policy/1', allow_profiling: true, allow_training: false, allow_model_export: true, allow_cleaned_export: false, allow_external_provider: false, allow_baseline_export: false,
  max_missing_fraction: 0.1234567, min_group_size: 10, min_labeled_rows: 200, min_minority_rows: 40, review_expiry_hours: 72, max_budget: { max_seconds: 100, max_memory_mb: 2048, max_trials: 16 },
}

describe('editing the rules', () => {
  it('changes nothing when nothing was edited, even values that do not show exactly', () => {
    expect(policyOf(policy, draftOf(policy))).toEqual(policy)
  })
  it('turns what a person typed into what is stored, and leaves the rest', () => {
    const draft = draftOf(policy)
    draft.on.allow_training = true
    Object.assign(draft.amounts, { max_missing_fraction: '29', 'max_budget.max_seconds': '7.5', min_group_size: '25' })
    expect(policyOf(policy, draft)).toEqual({ ...policy, allow_training: true, max_missing_fraction: 0.29, min_group_size: 25, max_budget: { ...policy.max_budget, max_seconds: 450 } })
    expect(policy.max_budget.max_seconds).toBe(100)
  })
  it('names what changed', () => {
    expect(changedRules({ allow_training: false, max_missing_fraction: 0.4 })).toEqual(['Train models: not allowed', 'Missing values in a model field, before a review: 40 percent at most'])
  })
})
