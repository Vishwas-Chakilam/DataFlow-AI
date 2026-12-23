import { describe, expect, it } from 'vitest'
import type { DatasetVersion, JoinStepResult } from '../../../api/types'
import { choices, defaultName, emptyDraft, fromRecipe, newStep, removeStep, rowSum, setFile, stepSentences, toRecipe, type Draft } from './recipe'

const step = (file: string, to = 0) => ({ ...newStep(), file, to, keys: [{ left: 'a', right: 'b' }] })
const chain: Draft = { base: 'A', steps: [step('B'), step('C', 1), step('D')] }

describe('building a recipe', () => {
  it('says what is missing before anything is sent', () => {
    expect(toRecipe(emptyDraft())).toEqual({ missing: 'Choose every file.' })
    expect(toRecipe({ base: 'A', steps: [step('A')] })).toEqual({ missing: 'Each file can be used once.' })
    expect(toRecipe({ base: 'A', steps: [{ ...newStep(), file: 'B' }] })).toEqual({ missing: 'Choose the matching columns.' })
    expect(toRecipe({ base: 'A', steps: [{ ...step('B'), keys: [{ left: 'a', right: 'b' }, { left: 'a', right: 'c' }] }] })).toEqual({ missing: 'Use each column once per file.' })
  })
  it('keeps a recipe the same through the form', () => {
    const made = toRecipe(chain)
    expect('recipe' in made && fromRecipe(made.recipe)).toEqual(chain)
  })
  it('clears columns of a file that was changed, wherever they were used', () => {
    const changed = setFile(chain, 1, 'X')
    expect(changed.steps.map((s) => s.keys[0])).toEqual([{ left: 'a', right: '' }, { left: '', right: 'b' }, { left: 'a', right: 'b' }])
  })
  it('removes files that depended on the removed one and renumbers the rest', () => {
    expect(removeStep(chain, 0)).toEqual({ base: 'A', steps: [step('D')] })
    expect(removeStep({ base: 'A', steps: [step('B'), step('C'), step('D', 2)] }, 0).steps.map((s) => [s.file, s.to])).toEqual([['C', 0], ['D', 1]])
  })
  it('offers the newest ready version of each file', () => {
    const v = (id: string, dataset_id: string, number: number, status = 'ready') => ({ id, dataset_id, number, status, dataset_name: dataset_id }) as DatasetVersion
    expect(choices([v('1', 'b', 1), v('2', 'b', 2), v('3', 'b', 3, 'rejected'), v('4', 'a', 1)]).map((x) => x.id)).toEqual(['4', '2'])
  })
  it('names the result without file endings', () => {
    expect(defaultName(['products.csv', 'names.csv.gz'])).toBe('products + names')
  })
})

describe('explaining a step', () => {
  const result = {
    position: 1, to: 0, keep: 'all', rows_before: 600, matched: 580, unmatched: 20, blank: 10, added_rows: 30, added_matched: 26, added_unmatched: 4, added_blank: 0,
    extra_rows: 0, dropped: 0, rows_after: 600,
  } as JoinStepResult
  it('uses plain words', () => {
    expect(stepSentences(result, ['products', 'names'])).toEqual([
      '580 of 600 rows have a match in names.',
      '20 rows without a match are kept, with blanks in the added columns. 10 of them have no value to match on.',
      '4 rows of names are not used, because nothing matches.',
    ])
    expect(stepSentences({ ...result, blank: 20, keep: 'matching' }, ['products', 'names'])[1]).toBe('20 rows without a match are left out. None of them has a value to match on.')
  })
  it('shows a sum that adds up', () => {
    expect(rowSum({ ...result, dropped: 20, extra_rows: 5, rows_after: 585 })).toBe('600 − 20 left out + 5 repeated = 585')
  })
})
