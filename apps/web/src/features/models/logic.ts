import type { Algorithm, ModelIdea, ModelView, Run } from '../../api/types'
import type { Label } from '../../components/words'

/* --- choosing --------------------------------------------------------------------------------- */

export const GOAL: Record<ModelIdea['task'], string> = {
  binary: 'Yes or no', multiclass: 'Which category', regression: 'How much', forecast: 'What comes next', groups: 'Similar records', unusual: 'Unusual records',
}

export const READINESS: Record<ModelIdea['readiness'], Label> = {
  ready: { word: 'Good to go', tone: 'good', icon: 'done' },
  caution: { word: 'Possible, with care', tone: 'attention', icon: 'alert' },
  not_ready: { word: 'Not enough data yet', tone: 'neutral', icon: 'skip' },
}

/** Two quick ones to start with. The person adds or removes any. */
export const firstPick = (idea: ModelIdea): string[] => {
  const offered = idea.algorithms ?? []
  const usual = ['linear', 'smoothing', 'forest', 'kmeans', 'isolation'].filter((a) => offered.includes(a))
  return usual.length ? usual.slice(0, 2) : offered.slice(0, 1)
}

export const offeredFor = (idea: ModelIdea, all: Algorithm[]): Algorithm[] => all.filter((a) => a.technical_names[idea.task])

/* --- training --------------------------------------------------------------------------------- */

export interface Step { key: string; word: string; state: 'waiting' | 'working' | 'done' }

/** What each chosen model is doing, read from the training stage's progress code. */
export function modelSteps(run: Run, all: Algorithm[]): Step[] {
  const task = run.prediction_contract?.task ?? 'binary'
  const train = run.nodes.find((n) => n.kind === 'train')
  const pack = run.nodes.find((n) => n.kind === 'export')
  const chosen = (run.plan.graph.nodes.find((n) => n.kind === 'train')?.params?.candidates ?? []) as string[]
  const order = all.filter((a) => a.technical_names[task] && chosen.includes(a.key)).map((a) => a.key)
  const code = (pack?.state === 'active' ? pack : train)?.progress_code ?? ''
  const [, phase, current] = /^(training|finishing|checking)_(.+)$/.exec(code) ?? []
  const last = ['scoring_holdout', 'done'].includes(code)
  return order.map((key, i) => {
    if (pack?.state === 'completed') return { key, word: 'Finished', state: 'done' }
    if (pack?.state === 'active') return key === current ? { key, word: 'Checking the download', state: 'working' } : { key, word: 'Trained', state: 'done' }
    if (train?.state === 'completed') return { key, word: 'Trained', state: 'done' }
    if (train?.state === 'active' && last) return { key, word: 'Final test', state: 'working' }
    if (train?.state !== 'active' || !phase) return { key, word: 'Waiting', state: 'waiting' }
    if (phase === 'finishing') return key === current ? { key, word: 'Building the final model', state: 'working' } : { key, word: 'Compared', state: 'done' }
    const now = order.indexOf(current ?? '')
    return i < now ? { key, word: 'Compared', state: 'done' } : i === now ? { key, word: 'Learning and testing', state: 'working' } : { key, word: 'Waiting', state: 'waiting' }
  })
}

/* --- results ---------------------------------------------------------------------------------- */

export type ModelResult = NonNullable<ModelView['models']>[number]

export const RESULT: Record<ModelResult['status'], Label> = {
  ready: { word: 'Ready', tone: 'good', icon: 'done' },
  not_better: { word: 'Not good enough', tone: 'neutral', icon: 'skip' },
  failed: { word: 'Did not finish', tone: 'problem', icon: 'failed' },
  skipped: { word: 'Not tried', tone: 'neutral', icon: 'skip' },
}

export interface Plot { x: (index: number) => number; y: (value: number) => number; ticks: number[] }

/** Round axis steps that cover every value, starting at zero unless the values sit far above it. */
export function axis(values: number[], steps = 4): { low: number; high: number; ticks: number[] } {
  const [min, max] = [Math.min(...values), Math.max(...values)]
  const from = min >= 0 && min < max / 2 ? 0 : min
  const span = max - from || Math.abs(max) || 1
  const rough = span / steps
  const power = 10 ** Math.floor(Math.log10(rough))
  const step = ([1, 2, 5, 10].find((n) => n * power >= rough) ?? 10) * power
  const low = Math.floor(from / step) * step
  const high = Math.max(Math.ceil(max / step) * step, low + step)
  const ticks = Array.from({ length: Math.round((high - low) / step) + 1 }, (_, i) => Number((low + i * step).toPrecision(12)))
  return { low, high, ticks }
}
