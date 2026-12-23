import type { DatasetVersion, JoinPreview, JoinRecipe, JoinStepResult, JoinSuggestion } from '../../../api/types'
import { count, plural } from '../../../components/format'

export type Keep = JoinStepResult['keep']
export type Compare = JoinStepResult['compare']
export interface DraftStep { file: string; to: number; keys: { left: string; right: string }[]; keep: Keep; compare: Compare }
export interface Draft { base: string; steps: DraftStep[] }

export const MAX_FILES = 5
export const MAX_KEYS = 5
export const newStep = (): DraftStep => ({ file: '', to: 0, keys: [{ left: '', right: '' }], keep: 'all', compare: 'exact' })
export const emptyDraft = (): Draft => ({ base: '', steps: [newStep()] })

export const COMPARE: Record<Compare, string> = {
  exact: 'As written', case: 'Ignoring upper and lower case', number: 'As numbers, so 007 and 7 are the same',
}
export const KEEP: Record<Keep, string> = { all: 'Keep them, with blanks', matching: 'Leave them out' }
export const EXACT_TERM: Record<Keep, string> = { all: 'Left outer join', matching: 'Inner join' }

/** The newest ready version of each file. Older versions stay out of the lists. */
export function choices(versions: DatasetVersion[]): DatasetVersion[] {
  const newest = new Map<string, DatasetVersion>()
  for (const v of versions) if (v.status === 'ready' && (newest.get(v.dataset_id)?.number ?? 0) < v.number) newest.set(v.dataset_id, v)
  return [...newest.values()].sort((a, b) => a.dataset_name.localeCompare(b.dataset_name))
}

export const fromSuggestion = (s: JoinSuggestion): Draft => ({ base: s.left, steps: [{ ...newStep(), file: s.right, keys: s.keys, compare: s.compare }] })

export const fromRecipe = (recipe: JoinRecipe): Draft => ({
  base: recipe.base,
  steps: recipe.steps.map((s) => ({ file: s.dataset_version_id, to: s.to ?? 0, keys: s.keys, keep: s.keep ?? 'all', compare: s.compare ?? 'exact' })),
})

/** Changing a file clears the columns chosen from it, in its own step and in every later step that used it. */
export function setFile(draft: Draft, position: number, file: string): Draft {
  const steps = draft.steps.map((s, i) => ({
    ...s, file: i + 1 === position ? file : s.file,
    keys: s.keys.map((k) => ({ left: s.to === position ? '' : k.left, right: i + 1 === position ? '' : k.right })),
  }))
  return { base: position === 0 ? file : draft.base, steps }
}

/** Removing a file also removes the ones that were matched with it. */
export function removeStep(draft: Draft, index: number): Draft {
  const gone = new Set([index + 1])
  draft.steps.forEach((s, i) => { if (gone.has(s.to)) gone.add(i + 1) })
  const shift = (position: number) => position - [...gone].filter((g) => g < position).length
  return { ...draft, steps: draft.steps.filter((_, i) => !gone.has(i + 1)).map((s) => ({ ...s, to: shift(s.to) })) }
}

/** The recipe to send, or what is still missing. */
export function toRecipe(draft: Draft): { recipe: JoinRecipe } | { missing: string } {
  const files = [draft.base, ...draft.steps.map((s) => s.file)]
  if (files.some((f) => !f)) return { missing: 'Choose every file.' }
  if (new Set(files).size < files.length) return { missing: 'Each file can be used once.' }
  if (draft.steps.some((s) => s.keys.some((k) => !k.left || !k.right))) return { missing: 'Choose the matching columns.' }
  if (draft.steps.some((s) => new Set(s.keys.map((k) => k.left)).size < s.keys.length || new Set(s.keys.map((k) => k.right)).size < s.keys.length)) {
    return { missing: 'Use each column once per file.' }
  }
  return { recipe: { base: draft.base, steps: draft.steps.map(({ file, ...s }) => ({ ...s, dataset_version_id: file })) } }
}

const stem = (name: string) => name.replace(/(\.[A-Za-z0-9]{2,8}){1,2}$/, '')
export const defaultName = (labels: string[]) => labels.map(stem).join(' + ').slice(0, 200)

export const keyText = (keys: { left: string; right: string }[]) => keys.map((k) => (k.left === k.right ? k.left : `${k.left} = ${k.right}`)).join(', ')

/** What one step does to the rows, in the order a person would ask about it. */
export function stepSentences(step: JoinStepResult, labels: string[]): string[] {
  const added = labels[step.position]!
  const found = [`${count(step.matched)} of ${plural(step.rows_before, 'row')} have a match in ${added}.`]
  if (step.unmatched) {
    const why = step.blank ? ` ${step.blank === step.unmatched ? 'None of them has' : `${count(step.blank)} of them have no`}${step.blank === step.unmatched ? ' a' : ''} value to match on.` : ''
    found.push(`${plural(step.unmatched, 'row')} without a match ${step.unmatched === 1 ? 'is' : 'are'} ${step.keep === 'all' ? 'kept, with blanks in the added columns' : 'left out'}.${why}`)
  }
  if (step.added_unmatched) found.push(`${plural(step.added_unmatched, 'row')} of ${added} ${step.added_unmatched === 1 ? 'is' : 'are'} not used, because nothing matches.`)
  return found
}

/** The sum behind the row count: what was there, what was left out, what was repeated. */
export const rowSum = (s: JoinStepResult) => `${count(s.rows_before)} − ${count(s.dropped)} left out + ${count(s.extra_rows)} repeated = ${count(s.rows_after)}`

export const renamed = (preview: JoinPreview) => preview.columns.filter((c) => c.name !== c.source_name)
export const repeatsRows = (preview: JoinPreview) => preview.steps.some((s) => s.extra_rows > 0)
