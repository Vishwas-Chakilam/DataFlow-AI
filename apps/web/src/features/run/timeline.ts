import type { NodeView, TimelineAttempt, TimelineView } from '../../api/types'
import { duration, humanize, plural } from '../../components/format'
import { errorWord } from '../../components/words'

const WORK: Record<string, string> = { check_file: 'Checking the file', check_connection: 'Testing a connection', import_source: 'Importing from a data store', plan_initial: 'Planning', plan_replan: 'Planning again' }
export const workWord = (work: string) => WORK[work] ?? humanize(work)

export type SpanKind = 'waiting' | 'working' | 'failed' | 'person'
/** Times are seconds since the run was created. */
export interface Span { kind: SpanKind; from: number; to: number; text: string }
export interface Row { id: string; title: string; spans: Span[]; waited: number; worked: number; person: number; attempts: number; outcome: TimelineAttempt['outcome'] | null; story: string | null }
export interface Timeline { rows: Row[]; end: number }

const WENT_WRONG = new Set(['failed', 'lost'])

function ending(a: TimelineAttempt): string {
  if (a.outcome === 'failed') return `failed: ${lower(errorWord(a.error_code ?? 'internal'))}`
  if (a.outcome === 'lost') return 'then its worker stopped responding'
  return { started: 'still working', committed: 'finished', recovered: 'found its result already saved', cancelled: 'was stopped' }[a.outcome]
}
const lower = (text: string) => text.charAt(0).toLowerCase() + text.slice(1)
const lasted = (seconds: number) => duration(Math.max(0, seconds))

/** What went wrong in one step and what happened next, in sentences. Null when nothing went wrong. */
export function story(attempts: TimelineAttempt[], state: { node?: NodeView; live: boolean; leftOut: string[] }): string | null {
  const cost = state.leftOut.length ? ` ${state.leftOut.join(', ')} ${state.leftOut.length === 1 ? 'was' : 'were'} left out because of it.` : ''
  if (!attempts.some((a) => WENT_WRONG.has(a.outcome) || a.outcome === 'recovered')) {
    // The work itself went well, but what it found means that the run must not go on from here.
    return state.node?.state === 'failed' && state.node.reason ? `${state.node.reason}${cost}` : null
  }
  const said = attempts.map((a, i) => {
    const next = attempts[i + 1]
    if (a.outcome === 'recovered') return 'Its result had already been saved, so nothing was done twice.'
    if (a.outcome === 'committed') return i > 0 ? 'That worked.' : ''
    if (a.outcome === 'started') return i > 0 ? 'That attempt is still working.' : ''
    if (a.outcome === 'cancelled') return 'Then it was stopped.'
    const what = a.outcome === 'lost' ? 'The worker doing it stopped responding.' : `${errorWord(a.error_code ?? 'internal')}.`
    if (next) {
      const gap = seconds(a.finished_at ?? a.started_at, next.started_at)
      const after = gap >= 1 ? ` after ${lasted(gap)}` : ' straight away'
      return a.outcome === 'lost' && a.worker !== next.worker ? `${what} Another worker took over${after}.` : `${what} It was tried again${after}.`
    }
    const ended = !state.live || state.node?.state === 'failed'
    if (!ended) return `${what} It will be tried again.`
    return `${what} ${attempts.length > 1 ? `It was not tried again after ${attempts.length} attempts.` : 'It was not tried again.'}${cost}`
  })
  return said.filter(Boolean).join(' ')
}

const seconds = (from: string, to: string) => (Date.parse(to) - Date.parse(from)) / 1000

export function buildTimeline(view: TimelineView, nodes: NodeView[], titleOf: (id: string) => string, leftOut: (id: string) => string[]): Timeline {
  const live = !view.finished_at
  const now = view.finished_at ?? view.server_time
  const at = (iso: string | null | undefined) => Math.max(0, seconds(view.created_at, iso ?? now))
  const end = at(now)
  const groups = new Map<string, TimelineAttempt[]>()
  for (const a of view.attempts) {
    const key = `${a.source}:${a.step}`
    groups.set(key, [...(groups.get(key) ?? []), a])
  }
  const rows: Row[] = []

  const first = view.attempts[0]
  const firstAt = first ? Math.max(0, at(first.started_at) - (first.queue_seconds ?? 0)) : end
  if (firstAt > 0) {
    const text = `Waited ${lasted(firstAt)} for the run to be picked up`
    rows.push({ id: 'start', title: 'Starting', spans: [{ kind: 'waiting', from: 0, to: firstAt, text }], waited: firstAt, worked: 0, person: 0, attempts: 0, outcome: null, story: null })
  }

  for (const [id, attempts] of groups) {
    const { source, step } = attempts[0]!
    const spans: Span[] = []
    attempts.forEach((a, i) => {
      const from = at(a.started_at)
      const to = Math.max(from, a.finished_at ? at(a.finished_at) : a.outcome === 'started' ? end : from)
      const queued = Math.max(0, from - (a.queue_seconds ?? 0))
      const before = attempts[i - 1]
      if (before) {
        const ended = at(before.finished_at ?? before.started_at)
        if (queued > ended) spans.push({ kind: 'waiting', from: ended, to: queued, text: `Waited ${lasted(queued - ended)} before trying again` })
      }
      if (from > queued) spans.push({ kind: 'waiting', from: queued, to: from, text: `Waited ${lasted(from - queued)} for a free worker` })
      const name = attempts.length > 1 ? `Attempt ${a.attempt}` : 'Worked'
      const spent = attempts.length > 1 ? ` worked ${lasted(to - from)}, ` : ` ${lasted(to - from)}, `
      spans.push({ kind: WENT_WRONG.has(a.outcome) ? 'failed' : 'working', from, to, text: `${name}${spent}${ending(a)}` })
    })
    if (source === 'stage') {
      for (const r of view.reviews.filter((v) => v.node_id === step)) {
        const [from, to] = [at(r.opened_at), at(r.decided_at)]
        if (to > from) spans.push({ kind: 'person', from, to, text: `Waited ${lasted(to - from)} for a person to decide` })
      }
    }
    const node = source === 'stage' ? nodes.find((n) => n.node_id === step) : undefined
    rows.push({
      id, title: source === 'stage' ? titleOf(step) : workWord(step), spans, ...totals(spans), attempts: attempts.length, outcome: attempts.at(-1)!.outcome,
      story: story(attempts, { node, live, leftOut: source === 'stage' ? leftOut(step) : [] }),
    })
  }

  const pauses = view.pauses.map((p): Span => {
    const [from, to] = [at(p.paused_at), at(p.resumed_at)]
    return { kind: 'person', from, to, text: `Paused for ${lasted(to - from)}${p.resumed_at || !live ? '' : ' so far'}` }
  })
  if (pauses.length) rows.push({ id: 'paused', title: 'Paused by a person', spans: pauses, ...totals(pauses), attempts: 0, outcome: null, story: null })
  return { rows, end }
}

function totals(spans: Span[]) {
  const sum = (...kinds: SpanKind[]) => spans.filter((s) => kinds.includes(s.kind)).reduce((n, s) => n + s.to - s.from, 0)
  return { waited: sum('waiting'), worked: sum('working', 'failed'), person: sum('person') }
}

export interface Cut { from: number; to: number; keep: number }
export interface Scale { at: (second: number) => number; ticks: { at: number; label: string }[]; cuts: { at: number; hidden: number }[] }

const STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400, 28800, 86400]

/** Positions are shares of the width. A long wait for a person is drawn short, or it would hide all the work beside it. */
export function scale({ rows, end }: Timeline): Scale {
  const busy = merge(rows.flatMap((r) => r.spans.filter((s) => s.kind !== 'person')))
  const idle: { from: number; to: number }[] = []
  let last = 0
  for (const b of [...busy, { from: end, to: end }]) {
    if (b.from > last) idle.push({ from: last, to: b.from })
    last = Math.max(last, b.to)
  }
  const active = end - idle.reduce((n, i) => n + i.to - i.from, 0)
  const keep = Math.max(active * 0.15, 1)
  const cuts: Cut[] = idle.filter((i) => i.to - i.from > Math.max(keep * 3, 30)).map((i) => ({ ...i, keep }))
  const shown = (t: number) => t - cuts.reduce((n, c) => n + (t <= c.from ? 0 : ((Math.min(t, c.to) - c.from) * (c.to - c.from - c.keep)) / (c.to - c.from)), 0)
  const width = shown(end) || 1
  const at = (t: number) => shown(Math.min(end, Math.max(0, t))) / width
  const step = STEPS.find((s) => width / s <= 6) ?? Math.ceil(width / 6 / 86400) * 86400
  const ticks: Scale['ticks'] = []
  // Elapsed time stays true after a cut, so ticks are placed inside each uncut stretch.
  let from = 0
  for (const stretch of [...cuts, { from: end, to: end }]) {
    for (let t = Math.ceil(from / step) * step; t <= stretch.from; t += step) {
      if (!ticks.length || at(t) - ticks.at(-1)!.at > 0.1) ticks.push({ at: at(t), label: t === 0 ? '0' : tickLabel(t) })
    }
    from = stretch.to
  }
  return { at, ticks, cuts: cuts.map((c) => ({ at: at((c.from + c.to) / 2), hidden: c.to - c.from - c.keep })) }
}

function tickLabel(t: number): string {
  const parts = [[86400, 'd'], [3600, 'h'], [60, 'min'], [1, 's']] as const
  const words: string[] = []
  let rest = Math.round(t)
  for (const [size, unit] of parts) {
    if (rest >= size) { words.push(`${Math.floor(rest / size)} ${unit}`); rest %= size }
  }
  return words.slice(0, 2).join(' ')
}

function merge(spans: { from: number; to: number }[]) {
  const found: { from: number; to: number }[] = []
  for (const s of spans.toSorted((a, b) => a.from - b.from)) {
    const last = found.at(-1)
    if (last && s.from <= last.to) last.to = Math.max(last.to, s.to)
    else found.push({ from: s.from, to: s.to })
  }
  return found
}

/** The whole row for a screen reader and for the box that opens beside it. */
export const rowText = (row: Row) => `${row.title}. ${row.spans.map((s) => s.text).join('. ')}.`

export function summary(t: Timeline): string {
  const retried = t.rows.filter((r) => r.attempts > 1).length
  const [waited, worked, person] = (['waited', 'worked', 'person'] as const).map((k) => t.rows.reduce((n, r) => n + r[k], 0))
  return [
    `${lasted(worked!)} of work and ${lasted(waited!)} of waiting, added up over ${plural(t.rows.filter((r) => r.attempts > 0).length, 'step')}.`,
    person! > 0 && `${lasted(person!)} waiting for a person.`,
    retried > 0 && `${plural(retried, 'step')} had to be tried more than once.`,
  ].filter(Boolean).join(' ')
}
