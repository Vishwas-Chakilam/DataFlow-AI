import type { Budget, Run, RunCreate } from '../../api/types'
import { EMPTY_OBJECTIVE, objectiveErrors, toContract, type Objective } from './roles'

export type DateOrder = 'day_first' | 'month_first'

export interface RunForm {
  eventId: string
  order: string
  dateOrder: Record<string, DateOrder>
  units: Record<string, string>
  goal: 'describe' | 'predict'
  objective: Objective
  /** A published workflow revision, or empty when Luna plans. */
  workflow: string
  /** The organization's skills Luna may use, or null for every one that is on. */
  skills: string[] | null
  limits: { minutes: string; memory: string; trials: string }
}

export function newForm(budget: Budget, workflow = ''): RunForm {
  return {
    eventId: '', order: '', dateOrder: {}, units: {}, goal: 'describe', objective: EMPTY_OBJECTIVE, workflow, skills: null,
    limits: { minutes: String(budget.max_seconds / 60), memory: String(budget.max_memory_mb), trials: String(budget.max_trials) },
  }
}

/** The setup of an earlier run, ready to use on another file. */
export function formFromRun(run: Run): RunForm {
  const { data_contract: data, prediction_contract: asked } = run
  // Other goals are set up on the Models page, so this form starts them as a description.
  const p = asked && (asked.task === 'binary' || asked.task === 'regression') ? { ...asked, task: asked.task } : null
  return {
    ...newForm(run.budget, run.mode === 'template' ? run.plan.id : ''),
    eventId: data.event_id_column ?? '', order: data.order_column ?? '', dateOrder: data.date_order ?? {}, units: data.units ?? {},
    goal: p ? 'predict' : 'describe',
    skills: run.skills,
    objective: p ? {
      task: p.task, unit: p.prediction_unit, target: p.target_column ?? '', positive: p.positive_label ?? '', negative: p.negative_labels ?? [],
      time: p.prediction_time_column ?? '', horizon: p.horizon_days ? String(p.horizon_days) : '', group: p.group_column ?? '',
      known: Object.fromEntries((p.feature_columns ?? []).map((c) => [c, 'known' as const])),
      missCost: String(p.cost_false_negative), alarmCost: String(p.cost_false_positive),
    } : EMPTY_OBJECTIVE,
  }
}

/** The picked skills that can still be used; one that was switched off or deleted would stop the run from starting. */
export const stillOn = (picked: string[] | null, on: string[]): string[] | null => picked && picked.filter((id) => on.includes(id))

/** Columns the setup names that this file does not have, with what each was used for. */
export function missingColumns(form: RunForm, columns: string[]): { column: string; uses: string[] }[] {
  const uses = new Map<string, string[]>()
  const need = (column: string, use: string) => {
    if (column && !columns.includes(column)) uses.set(column, [...(uses.get(column) ?? []), use])
  }
  need(form.eventId, 'event ID')
  need(form.order, 'order')
  Object.keys(form.dateOrder).forEach((c) => need(c, 'day and month order'))
  Object.keys(form.units).forEach((c) => need(c, 'unit'))
  if (form.goal === 'predict') {
    const { objective: o } = form
    need(o.target, 'outcome')
    need(o.time, 'prediction time')
    need(o.group, 'group')
    Object.keys(o.known).forEach((c) => { if (o.known[c] === 'known') need(c, 'known field') })
  }
  return [...uses].map(([column, list]) => ({ column, uses: list }))
}

/** Use another column everywhere this one was named, or drop it when there is no replacement. */
export function replaceColumn(form: RunForm, from: string, to: string | null): RunForm {
  const one = (name: string) => (name === from ? to ?? '' : name)
  const keys = <T,>(map: Record<string, T>): Record<string, T> =>
    Object.fromEntries(Object.entries(map).flatMap(([k, v]) => (k !== from ? [[k, v]] : to ? [[to, v]] : [])))
  const { objective: o } = form
  return {
    ...form, eventId: one(form.eventId), order: one(form.order), dateOrder: keys(form.dateOrder), units: keys(form.units),
    objective: { ...o, target: one(o.target), time: one(o.time), group: one(o.group), known: keys(o.known) },
  }
}

export function formErrors(form: RunForm, columns: string[], max: Budget): Record<string, string> {
  const errors: Record<string, string> = form.goal === 'predict' ? objectiveErrors(form.objective, columns) : {}
  const limit = (field: string, text: string, low: number, high: number, whole: boolean) => {
    const value = Number(text)
    if (!text.trim() || !(value >= low && value <= high) || (whole && !Number.isInteger(value))) errors[`budget.${field}`] = `Use a ${whole ? 'whole ' : ''}number from ${low} to ${high.toLocaleString('en-US')}.`
  }
  limit('max_seconds', form.limits.minutes, 0.5, max.max_seconds / 60, false)
  limit('max_memory_mb', form.limits.memory, 256, max.max_memory_mb, true)
  limit('max_trials', form.limits.trials, 1, max.max_trials, true)
  return errors
}

export function toRequest(form: RunForm, columns: string[], versionId: string, baseline: string | null): RunCreate {
  return {
    dataset_version_id: versionId,
    data_contract: {
      event_id_column: form.eventId || null, order_column: form.order || null, date_order: form.dateOrder,
      units: Object.fromEntries(Object.entries(form.units).map(([k, v]) => [k, v.trim()]).filter(([, v]) => v)),
    },
    prediction_contract: form.goal === 'predict' ? toContract(form.objective, columns) : null,
    plan_revision_id: form.workflow || null,
    budget: { max_seconds: Math.round(Number(form.limits.minutes) * 60), max_memory_mb: Number(form.limits.memory), max_trials: Number(form.limits.trials) },
    baseline_run_id: baseline,
    skills: form.workflow ? null : form.skills, // a published workflow is not planned, so no skill is read
  }
}

/** The server may point inside a list, such as `feature_columns.0`; the message belongs to the list. */
export const errorAt = (errors: Record<string, string>, field: string): string | undefined =>
  errors[field] ?? Object.entries(errors).find(([key]) => key.startsWith(`${field}.`))?.[1]
