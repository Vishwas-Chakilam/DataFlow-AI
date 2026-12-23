import { describe, expect, it } from 'vitest'
import type { Algorithm, ModelIdea, Run } from '../../api/types'
import { axis, firstPick, modelSteps, offeredFor } from './logic'

const all = ['linear', 'forest', 'neural'].map((key) => ({ key, technical_names: { binary: key } })) as unknown as Algorithm[]
const run = (train: object, pack: object = { state: 'queued', progress_code: null }) => ({
  prediction_contract: { task: 'binary' },
  plan: { graph: { nodes: [{ id: 'train', kind: 'train', params: { candidates: ['neural', 'linear', 'forest'] } }] } },
  nodes: [{ kind: 'train', ...train }, { kind: 'export', ...pack }],
}) as unknown as Run
const words = (r: Run) => modelSteps(r, all).map((s) => `${s.key}: ${s.word}`)

describe('progress of each model', () => {
  it('follows the order models are trained in, not the order they were chosen in', () => {
    expect(words(run({ state: 'active', progress_code: 'training_forest' }))).toEqual(['linear: Compared', 'forest: Learning and testing', 'neural: Waiting'])
  })
  it('knows the last steps', () => {
    expect(words(run({ state: 'active', progress_code: 'finishing_linear' }))[0]).toBe('linear: Building the final model')
    expect(words(run({ state: 'completed' }, { state: 'active', progress_code: 'checking_neural' }))[2]).toBe('neural: Checking the download')
  })
  it('never goes back to waiting during the final test', () => {
    expect(new Set(modelSteps(run({ state: 'active', progress_code: 'scoring_holdout' }), all).map((s) => s.word))).toEqual(new Set(['Final test']))
  })
  it('waits while earlier stages work', () => {
    expect(new Set(modelSteps(run({ state: 'queued', progress_code: null }), all).map((s) => s.state))).toEqual(new Set(['waiting']))
  })
})

it('starts with simple models that this data can support', () => {
  const idea = { task: 'binary', algorithms: ['linear', 'neighbors', 'forest', 'neural'] } as ModelIdea
  expect(firstPick(idea)).toEqual(['linear', 'forest'])
  expect(firstPick({ ...idea, algorithms: ['mixture'] })).toEqual(['mixture'])
  expect(offeredFor({ ...idea, task: 'groups' }, all)).toEqual([])
})

it('uses round axis steps and starts at zero when the values allow it', () => {
  expect(axis([12, 88]).ticks).toEqual([0, 50, 100])
  expect(axis([980, 1020])).toMatchObject({ low: 980, high: 1020 })
  expect(axis([-5, 5]).ticks).toContain(0)
  expect(axis([3, 3]).ticks.length).toBeGreaterThan(1)
})
