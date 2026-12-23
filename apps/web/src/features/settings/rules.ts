import type { Policy } from '../../api/types'

export interface SwitchRule { path: string; label: string; hint?: string }
/** `scale` turns the stored value into the unit a person reads. */
export interface NumberRule { path: string; label: string; unit: string; min: number; max?: number; scale?: number }

export const RULES: { title: string; switches: SwitchRule[]; numbers: NumberRule[] }[] = [
  {
    title: 'What runs may do',
    switches: [
      { path: 'allow_profiling', label: 'Analyze data' },
      { path: 'allow_training', label: 'Train models' },
      { path: 'allow_external_provider', label: 'Use an outside planning model', hint: 'When off, Luna plans with its built-in rules.' },
    ],
    numbers: [
      { path: 'max_budget.max_seconds', label: 'Longest run', unit: 'minutes', min: 0.5, max: 120, scale: 60 },
      { path: 'max_budget.max_memory_mb', label: 'Most memory', unit: 'MB', min: 256, max: 16384 },
      { path: 'max_budget.max_trials', label: 'Training trials', unit: 'at most', min: 1, max: 64 },
    ],
  },
  {
    title: 'What can leave DataFlowAI',
    switches: [
      { path: 'allow_model_export', label: 'Download models' },
      { path: 'allow_cleaned_export', label: 'Download cleaned data' },
      { path: 'allow_baseline_export', label: 'Download models no better than the baseline' },
    ],
    numbers: [],
  },
  {
    title: 'When results count',
    switches: [],
    numbers: [
      { path: 'min_labeled_rows', label: 'Rows with a known outcome, to train', unit: 'rows at least', min: 50 },
      { path: 'min_minority_rows', label: 'Rows in the rarer outcome, to train', unit: 'rows at least', min: 10 },
      { path: 'max_missing_fraction', label: 'Missing values in a model field, before a review', unit: 'percent at most', min: 0, max: 100, scale: 0.01 },
      { path: 'min_group_size', label: 'Smallest group shown', unit: 'records', min: 2, max: 1000 },
      { path: 'review_expiry_hours', label: 'Time to answer a review', unit: 'hours', min: 1, max: 720 },
    ],
  },
]
const SWITCHES = RULES.flatMap((g) => g.switches)
const NUMBERS = RULES.flatMap((g) => g.numbers)

type Values = Record<string, unknown>
const read = (from: unknown, path: string) => path.split('.').reduce<unknown>((value, key) => (value as Values | undefined)?.[key], from)
const shown = (value: number, { scale = 1 }: NumberRule) => String(Number((value / scale).toFixed(4)))

export interface Draft { on: Record<string, boolean>; amounts: Record<string, string> }

export const draftOf = (policy: Policy): Draft => ({
  on: Object.fromEntries(SWITCHES.map((r) => [r.path, Boolean(read(policy, r.path))])),
  amounts: Object.fromEntries(NUMBERS.map((r) => [r.path, shown(Number(read(policy, r.path)), r)])),
})

/** The whole policy with the edits applied. A value nobody touched keeps its exact stored form. */
export function policyOf(policy: Policy, draft: Draft): Policy {
  const next = structuredClone(policy) as unknown as Values
  const before = draftOf(policy)
  for (const { path } of SWITCHES) next[path] = draft.on[path]
  for (const rule of NUMBERS) {
    const text = draft.amounts[rule.path]!
    if (text === before.amounts[rule.path]) continue
    const [key, inner] = rule.path.split('.') as [string, string?]
    const amount = Number(text) * (rule.scale ?? 1)
    const value = rule.scale === 0.01 ? Number(amount.toFixed(6)) : Math.round(amount)
    if (inner) (next[key] as Values)[inner] = value
    else next[key] = value
  }
  return next as unknown as Policy
}

/** The rules named in an audit entry, which records what changed; the limits on a run are recorded together. */
export function changedRules(detail: Values): string[] {
  return [
    ...SWITCHES.filter((r) => typeof detail[r.path] === 'boolean').map((r) => `${r.label}: ${detail[r.path] ? 'allowed' : 'not allowed'}`),
    ...NUMBERS.flatMap((r) => {
      const value = read(detail, r.path)
      return typeof value === 'number' ? [`${r.label}: ${shown(value, r)} ${r.unit}`] : []
    }),
  ]
}
