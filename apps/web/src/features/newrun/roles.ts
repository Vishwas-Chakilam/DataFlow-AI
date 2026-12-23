import type { PredictionContract } from '../../api/types'

/** Guesses about columns, from names and preview types only. They become hints a person can overrule, never decisions. */

const AFTERWARDS = new Set(['closed', 'close', 'closing', 'paid', 'settled', 'settlement', 'resolved', 'resolution', 'completed', 'completion',
  'cancelled', 'canceled', 'outcome', 'final', 'overdue', 'churned', 'delivered', 'returned', 'refunded', 'actual'])
const GENERIC = new Set(['payment', 'customer', 'client', 'order', 'invoice', 'date', 'time', 'is', 'has', 'flag', 'status', 'amount', 'count',
  'days', 'day', 'total', 'value', 'number', 'type', 'name', 'code', 'id', 'of', 'in', 'the', 'will', 'target', 'label', 'rate'])

const words = (name: string) => name.replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase().split(/[^\p{L}\p{N}]+/u).filter(Boolean)

export type Types = Record<string, string>
export const isDate = (type: string | undefined) => type === 'date' || type === 'datetime'

/** Why a field may not be safe to use for a prediction, or null. */
export function fieldWarning(name: string, type: string | undefined, target: string): string | null {
  const parts = words(name)
  if (parts.some((w) => AFTERWARDS.has(w))) return 'The name suggests it is filled in after the outcome is known.'
  const outcome = words(target).filter((w) => !GENERIC.has(w))
  if (parts.some((w) => outcome.includes(w))) return 'The name is close to the outcome. Check that it is known beforehand.'
  if (type === 'identifier') return 'IDs do not carry over to new records, so they are usually left out.'
  if (type === 'text') return 'Free text is usually left out of training.'
  return null
}

export const eventIdCandidates = (columns: string[], types: Types) =>
  columns.filter((c) => types[c] === 'identifier' && words(c).some((w) => w === 'id' || w === 'key' || w === 'number'))

export type Known = Record<string, 'known' | 'not_known'>

export interface Objective {
  task: 'binary' | 'regression'
  unit: string
  target: string
  positive: string
  negative: string[]
  time: string
  horizon: string
  known: Known
  group: string
  missCost: string
  alarmCost: string
}

export const EMPTY_OBJECTIVE: Objective = {
  task: 'binary', unit: '', target: '', positive: '', negative: [], time: '', horizon: '', known: {}, group: '', missCost: '1', alarmCost: '1',
}

/** Only fields someone marked as known are used. The outcome can never be one of them. */
export const knownFields = (objective: Objective, columns: string[]) =>
  columns.filter((c) => c !== objective.target && objective.known[c] === 'known')

export function toContract(o: Objective, columns: string[]): PredictionContract {
  const binary = o.task === 'binary'
  return {
    task: o.task,
    aggregate: 'sum',
    prediction_unit: o.unit.trim(),
    target_column: o.target,
    positive_label: binary ? o.positive.trim() || null : null,
    negative_labels: binary ? o.negative : [],
    prediction_time_column: o.time,
    horizon_days: o.horizon ? Number(o.horizon) : null,
    feature_columns: knownFields(o, columns),
    group_column: o.group || null,
    cost_false_negative: binary ? Number(o.missCost) || 0 : 1,
    cost_false_positive: binary ? Number(o.alarmCost) || 0 : 1,
  }
}

const labelKey = (value: string) => value.trim().replace(/\s+/g, ' ').toLowerCase()

/** What is still missing, keyed like the server's field errors so both show in the same place. */
export function objectiveErrors(o: Objective, columns: string[]): Record<string, string> {
  const errors: Record<string, string> = {}
  const at = (field: string, message: string) => { errors[`prediction_contract.${field}`] = message }
  if (!o.target) at('target_column', 'Choose the column that holds the outcome.')
  if (!o.unit.trim()) at('prediction_unit', 'Say what one prediction is about, for example “one issued invoice”.')
  if (!o.time) at('prediction_time_column', 'Choose the date on which the prediction would be made.')
  if (o.task === 'binary') {
    if (!o.positive.trim()) at('positive_label', 'Type the value that means yes.')
    if (o.negative.some((v) => labelKey(v) === labelKey(o.positive))) at('negative_labels', 'A value cannot mean both yes and no.')
    if (!(Number(o.missCost) > 0)) at('cost_false_negative', 'Use a number above 0.')
    if (!(Number(o.alarmCost) > 0)) at('cost_false_positive', 'Use a number above 0.')
  }
  if (o.horizon && !(Number.isInteger(Number(o.horizon)) && Number(o.horizon) >= 1 && Number(o.horizon) <= 3650)) at('horizon_days', 'Use a whole number of days from 1 to 3,650.')
  if (knownFields(o, columns).length === 0) at('feature_columns', 'Mark at least one field as known at that moment.')
  return errors
}
