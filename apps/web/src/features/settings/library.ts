import { queryOptions } from '@tanstack/react-query'
import { api, call } from '../../api/client'
import type { components } from '../../api/schema'
import type { Session } from '../../api/types'
import { count, duration, humanize, percent, plural } from '../../components/format'
import { FILE } from '../results/logic'

export type LibraryItem = components['schemas']['LibraryItem']

export const libraryQuery = () => queryOptions({ queryKey: ['library'], queryFn: () => call(api.GET('/api/v1/library')) })

export const kindWord = (kind: string) => FILE[kind]?.title ?? humanize(kind)

/** Every word typed must appear somewhere in the entry. */
export function findItems(items: LibraryItem[], search: string, kind: string): LibraryItem[] {
  const words = search.toLowerCase().split(/\s+/).filter(Boolean)
  return items.filter((item) => {
    if (kind && item.artifact.kind !== kind) return false
    const text = [item.name, item.note, item.saved_by, item.project_name, item.dataset_name, item.artifact.name, kindWord(item.artifact.kind)].join(' ').toLowerCase()
    return words.every((word) => text.includes(word))
  })
}

/** The policy as statements a person can act on. */
export function policyFacts(policy: Session['policy']): { title: string; facts: [string, string][] }[] {
  const allowed = (yes: boolean, no = 'Not allowed') => (yes ? 'Allowed' : no)
  const budget = policy.max_budget
  return [
    { title: 'What runs may do', facts: [
      ['Analyze data', allowed(policy.allow_profiling)],
      ['Train models', allowed(policy.allow_training)],
      ['Outside planning model', allowed(policy.allow_external_provider, 'Not allowed. Luna plans with its built-in rules')],
      ...(budget ? [['Largest run', `${duration(budget.max_seconds).replace(' 00 s', '')}, ${count(budget.max_memory_mb)} MB of memory, ${plural(budget.max_trials, 'training trial')}`] as [string, string]] : []),
    ] },
    { title: 'What can leave DataFlowAI', facts: [
      ['Models', allowed(policy.allow_model_export)],
      ['Cleaned data', allowed(policy.allow_cleaned_export)],
      ['Models no better than the baseline', allowed(policy.allow_baseline_export)],
    ] },
    { title: 'When results count', facts: [
      ['Rows with a known outcome, to train', `At least ${count(policy.min_labeled_rows)}`],
      ['Rows in the rarer outcome, to train', `At least ${count(policy.min_minority_rows)}`],
      ['Missing values in a model field', `Up to ${percent(policy.max_missing_fraction)} before a review is needed`],
      ['Smallest group shown', plural(policy.min_group_size, 'record')],
      ['Time to answer a review', plural(policy.review_expiry_hours, 'hour')],
    ] },
  ]
}
