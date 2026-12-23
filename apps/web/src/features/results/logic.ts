import type { Artifact, MissingColumn, ModelView, NodeView, Run, SummaryView } from '../../api/types'
import { decimal, percent } from '../../components/format'

/* --- exact decimals ---------------------------------------------------------------------------
   Control totals arrive as text so that they can be matched to a ledger. Nothing here passes them
   through a floating-point number. */

const DECIMAL = /^-?\d+(\.\d+)?$/

function scaled(value: string, places: number): bigint {
  const [whole = '0', fraction = ''] = value.replace('-', '').split('.')
  const digits = BigInt(whole + fraction.padEnd(places, '0'))
  return value.startsWith('-') ? -digits : digits
}

const placesOf = (value: string) => value.split('.')[1]?.length ?? 0

function unscaled(value: bigint, places: number): string {
  const digits = (value < 0n ? -value : value).toString().padStart(places + 1, '0')
  const fraction = places ? digits.slice(-places).replace(/0+$/, '') : ''
  const whole = places ? digits.slice(0, -places) : digits
  return `${value < 0n ? '-' : ''}${whole}${fraction ? `.${fraction}` : ''}`
}

/** "5856134.28" -> "5,856,134.28", every digit kept. */
export function exact(value: string): string {
  if (!DECIMAL.test(value)) return value
  const [whole = '', fraction] = value.replace('-', '').split('.')
  const cents = fraction?.length === 1 ? `${fraction}0` : fraction
  return `${value.startsWith('-') ? '−' : ''}${whole.replace(/\B(?=(\d{3})+$)/g, ',')}${cents ? `.${cents}` : ''}`
}

export function difference(before: string, after: string): string | null {
  if (!DECIMAL.test(before) || !DECIMAL.test(after)) return null
  const places = Math.max(placesOf(before), placesOf(after))
  return unscaled(scaled(after, places) - scaled(before, places), places)
}

/** Whether source = merged + held back + analyzed, to the last digit. Null when parts are withheld. */
export function totalsAgree(total: { source?: string | null; merged?: string | null; held_back?: string | null; analyzed: string }): boolean | null {
  const parts = [total.merged, total.held_back, total.analyzed]
  if (!total.source || parts.some((p) => !p)) return null
  const all = [total.source, ...(parts as string[])]
  const places = Math.max(...all.map(placesOf))
  return scaled(total.source, places) === (parts as string[]).reduce((sum, p) => sum + scaled(p, places), 0n)
}

const signed = (text: string) => (text.startsWith('−') || text === '0' ? text : `+${text}`)

/** "+1,200 (+8%)". A change from nothing has no percentage. */
export function change(before: number, after: number): string {
  if (before === after) return 'No change'
  const step = signed(decimal(after - before).replace(/^-/, '−'))
  return before === 0 ? step : `${step} (${after > before ? '+' : '−'}${percent(Math.abs(after - before), Math.abs(before))})`
}

export function exactChange(before: string | null, after: string | null): string {
  if (before === null || after === null) return '–'
  const step = difference(before, after)
  if (step === null) return '–'
  if (step === '0') return 'No change'
  const share = Number(before) === 0 ? '' : ` (${step.startsWith('-') ? '−' : '+'}${percent(Math.abs(Number(step)), Math.abs(Number(before)))})`
  return `${signed(exact(step))}${share}`
}

/** Difference between two shares, in percentage points. */
export function points(before: number, after: number): string {
  const step = 100 * (after - before)
  return `${step > 0 ? '+' : '−'}${Math.abs(step).toLocaleString('en-US', { maximumFractionDigits: 1 })} points`
}

/* --- rows ------------------------------------------------------------------------------------- */

export interface Share { label: string; value: number; tone: 'kept' | 'merged' | 'held' | 'rejected' | 'missing' | 'soft'; note?: string }

export const summaryRows = (s: SummaryView): Share[] => [
  { label: 'In the results', value: s.analyzed_rows, tone: 'kept' },
  { label: 'Repeats merged', value: s.merged_rows, tone: 'merged', note: 'Same ID and same facts as a row that was kept' },
  { label: 'Conflicts held back', value: s.quarantined_rows, tone: 'held', note: 'Same ID but different facts; not deleted' },
  { label: 'Unreadable rows set aside', value: s.rejected_rows, tone: 'rejected', note: 'Listed with reasons in the reject file' },
]

export const modelRows = (m: ModelView): Share[] => [
  { label: 'Used for training', value: m.train_rows, tone: 'kept' },
  { label: 'Held out for the final test', value: m.holdout_rows, tone: 'missing' },
  { label: 'Left out between the two', value: m.gap_rows, tone: 'merged', note: 'So that outcomes known late cannot leak into training' },
  { label: 'No outcome recorded', value: m.unlabeled_rows, tone: 'held' },
  { label: 'Outcome not settled yet', value: m.unresolved_rows, tone: 'held', note: 'Neither yes nor no, such as pending' },
  { label: 'Left out for another reason', value: m.unusable_rows, tone: 'rejected', note: 'Such as no usable prediction time' },
]

export const sumOf = (rows: Share[]) => rows.reduce((sum, r) => sum + r.value, 0)

/* --- models ----------------------------------------------------------------------------------- */

const METRIC: Record<string, { label: string; meaning: string }> = {
  pr_auc: { label: 'PR-AUC', meaning: 'How well it ranks true cases first. Higher is better; 1 is perfect.' },
  roc_auc: { label: 'ROC-AUC', meaning: 'Chance that a true case ranks above another. Higher is better; 0.5 is guessing.' },
  precision: { label: 'Precision', meaning: 'Of the rows it flags, the share that are right.' },
  recall: { label: 'Recall', meaning: 'Of the true cases, the share it flags.' },
  brier: { label: 'Brier score', meaning: 'Average squared error of the probabilities. Lower is better.' },
  error_cost_per_row: { label: 'Error cost per row', meaning: 'Average cost of mistakes, using the costs you gave. Lower is better.' },
  mae: { label: 'Mean absolute error', meaning: 'Average size of a miss. Lower is better.' },
  accuracy: { label: 'Accuracy', meaning: 'Share of answers that are right.' },
  balanced_accuracy: { label: 'Balanced accuracy', meaning: 'Like accuracy, but every answer counts equally, however rare. Higher is better.' },
  separation: { label: 'Separation (silhouette)', meaning: 'How clearly the groups stand apart, from -1 to 1. Higher is better.' },
  steadiness: { label: 'Steadiness (adjusted Rand index)', meaning: 'How alike the groups are when learned from other records. 1 is identical.' },
  found: { label: 'Planted odd records found', meaning: 'Records were made odd on purpose; this is the share it noticed.' },
  flagged: { label: 'Ordinary records flagged', meaning: 'Share of normal records it calls unusual.' },
  mixed_found: { label: 'Found: mixed-up values', meaning: 'Odd records made by mixing values from different records.' },
  extreme_found: { label: 'Found: extreme values', meaning: 'Odd records made with extreme values.' },
  rmse: { label: 'Root mean squared error', meaning: 'Like the average miss, but large misses count more. Lower is better.' },
}
export const metricWord = (key: string) => METRIC[key] ?? { label: key.replaceAll('_', ' '), meaning: '' }

/** Views name the metric as people read it ("PR-AUC") and store its value under a key ("pr_auc"). */
export const metricKey = (name: string) => name.toLowerCase().replace(/[^a-z0-9]+/g, '_')

/** Scores line up in a column, so 0.5 is written 0.500. Large errors keep their usual form. */
export const score3 = (value: number) => (Math.abs(value) < 10 ? value.toFixed(3) : decimal(value))

export interface Scores { name: string; model: number; baseline: number | null; interval: [number, number] | null; unit: string | null; higher: boolean }

export function scores(view: ModelView): Scores | null {
  if (!view.metric) return null
  const key = metricKey(view.metric)
  const model = view.holdout_metrics?.[key]
  if (model === undefined) return null
  const [low, high] = view.holdout_interval ?? []
  return {
    name: view.metric, model, baseline: view.baseline_holdout_metrics?.[key] ?? null, unit: view.metric_unit ?? null, higher: view.metric_direction !== 'lower',
    interval: low === undefined || high === undefined ? null : [low, high],
  }
}

/* --- gaps ------------------------------------------------------------------------------------- */

/** Values that cannot be used. "Does not apply" is a real answer, so it is not a gap. */
export const unusable = (c: MissingColumn) => c.absent + c.unknown + c.invalid + c.ambiguous

/* --- stages that have not produced a view ----------------------------------------------------- */

export interface Why { icon: 'clock' | 'eye' | 'alert' | 'skip' | 'stop' | 'info'; title: string; text: string }

/** Why a result is not here, from the state of the stage that makes it. */
export function whyMissing(run: Run, kinds: string[]): Why {
  const nodes = run.nodes.filter((n) => kinds.includes(n.kind))
  const ended = ['completed', 'completed_partial', 'failed', 'cancelled'].includes(run.status)
  const pick = (...states: NodeView['state'][]) => nodes.find((n) => states.includes(n.state))
  const failed = pick('failed')
  if (failed) return { icon: 'alert', title: 'This stage did not finish', text: failed.reason ?? 'The run history shows what happened.' }
  const waiting = pick('waiting')
  if (waiting) return { icon: 'eye', title: 'Waiting for a review', text: waiting.reason ?? 'A reviewer needs to decide before this stage continues.' }
  const stopped = pick('cancelled')
  if (stopped) return { icon: 'stop', title: 'The run was stopped first', text: 'It was stopped before this stage finished. Results from stages that did finish are in the other tabs.' }
  const skipped = pick('skipped')
  if (skipped) return { icon: 'skip', title: 'This stage was skipped', text: skipped.reason ?? 'An earlier stage it needs did not finish.' }
  if (!ended && (nodes.length === 0 || pick('queued', 'active'))) {
    return { icon: 'clock', title: 'Not ready yet', text: pick('active') ? 'This stage is working now. Its results appear here when it finishes.' : 'The run has not reached this stage. Its results appear here when it does.' }
  }
  if (nodes.length === 0) return { icon: 'info', title: 'Not part of this plan', text: 'The plan for this run does not include this stage. The plan’s decisions say why.' }
  return { icon: 'info', title: 'No longer available', text: 'This stage finished, but its result has been deleted.' }
}

/* --- files ------------------------------------------------------------------------------------ */

export const FILE: Record<string, { title: string; text: string }> = {
  bundle: { title: 'Model', text: 'The trained model as a Python pickle file, with step-by-step instructions, the reasons behind it and an example.' },
  cleaned_csv: { title: 'Cleaned data', text: 'The rows in the results, with a status column where values are missing.' },
  rejects: { title: 'Rejected rows', text: 'Rows that could not be read, each with its reason.' },
  summary: { title: 'Summary', text: 'The headline, findings and row counts.' },
  profile: { title: 'Column profile', text: 'Types, gaps and ranges for each column.' },
  missingness: { title: 'Gaps by column', text: 'Counts of each kind of missing value.' },
  insights: { title: 'Findings', text: 'The figures behind every chart.' },
  segments: { title: 'Similar groups', text: 'Group sizes and what sets each apart.' },
  model_report: { title: 'Model report', text: 'Scores, exclusions and limits.' },
  parity: { title: 'Export check', text: 'The comparison of trained and exported predictions.' },
}
const ORDER = Object.keys(FILE)

/** Files people can use, main ones first, apart from working files that never leave the service. */
export function sortFiles(files: Artifact[]): { offered: Artifact[]; internal: Artifact[] } {
  const known = files.filter((f) => f.kind in FILE)
  return {
    offered: known.toSorted((a, b) => ORDER.indexOf(a.kind) - ORDER.indexOf(b.kind)),
    internal: files.filter((f) => !(f.kind in FILE)),
  }
}

export type Shell = 'unix' | 'windows' | 'notebook'

/** The same steps as the README inside the download. A forecast needs no input file. */
export function howToUse(shell: Shell, forecast: boolean): string {
  if (shell === 'notebook') {
    return ['import pickle, sys', 'import pandas as pd', '', 'folder = "path/to/the/unzipped/folder"', 'sys.path.insert(0, folder)',
      'with open(f"{folder}/model.pkl", "rb") as file:', '    model = pickle.load(file)  # only for files you trust', '',
      ...(forecast ? ['model.forecast()'] : ['table = pd.read_csv("input.csv", dtype=str, keep_default_na=False)', 'model.predict(table)'])].join('\n')
  }
  const [create, python] = shell === 'windows' ? ['py -3.12', '.venv\\Scripts\\python'] : ['python3.12', '.venv/bin/python']
  return [`${create} -m venv .venv`, `${python} -m pip install -r requirements.txt`, `${python} predict.py --check`,
    `${python} predict.py ${forecast ? '' : 'input.csv '}-o predictions.csv`].join('\n')
}

/* --- tabs ------------------------------------------------------------------------------------- */

export type Tab = 'overview' | 'data' | 'insights' | 'model' | 'downloads' | 'changes'
const TAB_FOR: Record<string, Tab> = {
  inspect: 'data', profile: 'data', standardize: 'data', deduplicate: 'data', missing: 'data', explore: 'insights', segment: 'insights', train: 'model', export: 'downloads', publish: 'downloads',
}
export const tabFor = (kind: string | undefined): Tab => TAB_FOR[kind ?? ''] ?? 'overview'
