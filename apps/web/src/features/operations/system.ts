import type { ActivityView, Alert, AlertRule, SystemView } from '../../api/types'
import { bytes, count, duration, humanize, percent, plural, secondsBetween } from '../../components/format'
import { errorWord, type Label } from '../../components/words'

const QUEUE: Record<string, string> = {
  orchestration: 'Planning and coordination', ingest: 'Checking, cleaning and exploring', train: 'Training and export', explore: 'Answering questions about results',
  control: 'Record keeping', connect: 'Reading connected data stores',
  memory: 'Keeping memories searchable', agent: 'Asking the language model', tools: 'Looking up data for answers',
}
export const queueWord = (queue: string) => QUEUE[queue] ?? humanize(queue)

const PART: Record<string, { name: string; job: string }> = {
  database: { name: 'Database', job: 'Keeps projects, runs and records' },
  storage: { name: 'File storage', job: 'Keeps uploaded files and results' },
  temporal: { name: 'Temporal', job: 'Carries each run from step to step and repeats what fails' },
  scanner: { name: 'Malware scanner', job: 'Checks every uploaded file' },
}
export const partWord = (component: string) =>
  component.startsWith('queue.') ? `Workers for ${queueWord(component.slice(6)).toLowerCase()}` : PART[component]?.name ?? humanize(component)
export const partJob = (component: string) => PART[component]?.job ?? ''

const REASON: Record<string, string> = { no_answer: 'It does not answer', too_slow: 'It takes too long to answer', no_worker: 'No worker is asking for this work' }
export const reasonWord = (reason: string | null) => (reason ? REASON[reason] : undefined) ?? 'It is not working'

export const STATE: Record<'ok' | 'down' | 'off', Label> = {
  ok: { word: 'Working', tone: 'good', icon: 'done' },
  down: { word: 'Not working', tone: 'problem', icon: 'failed' },
  off: { word: 'Turned off', tone: 'neutral', icon: 'minus' },
}

/** What a person should know first. Nothing is called healthy on old measurements. */
export function verdict(view: SystemView): { tone: 'good' | 'attention'; text: string } {
  if (view.checked_at === null) return { tone: 'attention', text: 'Nothing has been measured yet. The first measurements appear within a minute of the dispatcher starting.' }
  if (view.late) return { tone: 'attention', text: `The dispatcher last reported ${duration(secondsBetween(view.checked_at, view.server_time))} ago. It measures these parts and hands work over, so what you see below may be out of date and new work may not start. Check that the dispatcher is running.` }
  const down = [...view.components.map((c) => ({ name: partWord(c.component), state: c.state, reason: c.reason })), ...view.queues.map((q) => ({ name: partWord(`queue.${q.queue}`), state: q.state, reason: 'no_worker' }))].filter((c) => c.state === 'down')
  if (!down.length) return { tone: 'good', text: 'Every part that is turned on is working.' }
  const waits = `Work that needs ${down.length === 1 ? 'it' : 'them'} waits and continues once ${down.length === 1 ? 'it is' : 'they are'} back.`
  const stopped = (...names: string[]) => view.queues.some((q) => names.includes(q.queue) && q.state === 'down')
  const memory = stopped('memory') ? ' Runs continue without the memory service, but Luna finds fewer of its memories.' : ''
  const answers = stopped('agent', 'tools') ? ' Until then Luna cannot answer questions, and questions that wait too long end with a reason and can be asked again.' : ''
  const imports = stopped('connect') ? ' Connection tests and imports that wait too long fail with a reason and can be started again.' : ''
  return { tone: 'attention', text: `${plural(down.length, 'part is', 'parts are')} not working: ${down.map((d) => d.name).join(', ')}. ${waits}${imports}${memory}${answers}` }
}

export const WHY_NO_TEMPORAL: Record<Exclude<SystemView['temporal'], 'open'>, string> = {
  off: 'The dashboard is turned off in this installation.',
  not_owner: 'It lists the runs of every organization on this installation, so only the organization that runs the installation can open it. The timeline of each run shows you the same steps for your own runs.',
  role: 'Developers and admins can open it.',
}

// --- alerts -----------------------------------------------------------------------------------

export const RULE: Record<string, { name: string; limit: string; means: string }> = {
  stuck_work: { name: 'Work is stuck', limit: 'Minutes without progress', means: 'A run, a file check, an import or a hand-over has not moved. Paused runs and open reviews do not count.' },
  repeated_failures: { name: 'The same failure keeps happening', limit: 'Times in 24 hours', means: 'Attempts failed for one reason this often, even if a later attempt worked.' },
  component_down: { name: 'A part is not working', limit: 'Minutes without an answer', means: 'The database, file storage, Temporal, the scanner or a group of workers does not answer.' },
  disk_low: { name: 'The disk is nearly full', limit: 'Percent still free', means: 'Free space on the disk that holds files falls below this.' },
  old_signatures: { name: 'Virus signatures are old', limit: 'Days since they were published', means: 'The scanner has not received newer signatures.' },
}
export const ruleName = (rule: AlertRule | Alert) => RULE[rule.kind]?.name ?? humanize(rule.kind)

/** One alert in a sentence, and what to do about it. `run` is set when it is about one run. */
export function alertText(alert: Alert): { text: string; next: string; run?: string } {
  const d = alert.detail as Record<string, unknown>
  const since = (key: string) => duration(secondsBetween(String(d[key]), alert.last_seen_at))
  switch (alert.kind) {
    case 'stuck_work':
      if (d.what === 'run') return { text: `A run has not moved for ${since('since')}.`, next: 'Open its timeline to see the step it is in.', run: alert.subject }
      if (d.what === 'files') return { text: `${plural(Number(d.count), 'file')} still being checked, the oldest for ${since('since')}.`, next: 'Look at the scanner and at the workers that check files.' }
      if (d.what === 'imports') return { text: `${plural(Number(d.count), 'import')} still not finished, the oldest after ${since('since')}.`, next: 'Look at the connector and at the server the data comes from.' }
      return { text: `${plural(Number(d.count), 'message')} not handed over, the oldest for ${since('since')}.`, next: 'Look at the dispatcher and Temporal.' }
    case 'repeated_failures':
      return { text: `${errorWord(alert.subject)}, ${plural(Number(d.count), 'time')} in 24 hours.`, next: 'See the failures below for when it happens.' }
    case 'component_down':
      return { text: `${partWord(alert.subject)}: ${reasonWord(d.reason as string | null).toLowerCase()}, for ${since('since')}.`, next: 'Restart it, then check its log.' }
    case 'disk_low':
      return { text: `${bytes(Number(d.free))} of ${bytes(Number(d.total))} free (${percent(Number(d.free), Number(d.total))}).`, next: 'Delete datasets that are no longer needed, or give the disk more room.' }
    case 'old_signatures':
      return { text: `The newest signatures were published ${since('published')} before the last check.`, next: 'Check that the scanner can download updates.' }
    default:
      return { text: ruleName(alert), next: '' }
  }
}

// --- failures over time -----------------------------------------------------------------------

export interface FailureRow { code: string; name: string; total: number; counts: number[] }

/** One row per reason with a figure for every hour or day, including those with none. */
export function failureRows(view: ActivityView): { starts: string[]; rows: FailureRow[]; most: number } {
  const size = view.step === 'hour' ? 3_600_000 : 86_400_000
  const last = Math.floor(Date.parse(view.until) / size) * size
  const slots = view.step === 'hour' ? view.days * 24 : view.days
  const starts = Array.from({ length: slots }, (_, i) => new Date(last - (slots - 1 - i) * size).toISOString())
  const index = new Map(starts.map((s, i) => [Date.parse(s), i]))
  const rows = new Map<string, FailureRow>()
  for (const f of view.failures) {
    const row = rows.get(f.code) ?? { code: f.code, name: errorWord(f.code), total: 0, counts: starts.map(() => 0) }
    rows.set(f.code, row)
    const slot = index.get(Date.parse(f.at))
    if (slot === undefined) continue
    row.total += f.count
    row.counts[slot]! += f.count
  }
  const found = [...rows.values()].filter((r) => r.total > 0).sort((a, b) => b.total - a.total || a.code.localeCompare(b.code))
  return { starts, rows: found, most: Math.max(1, ...found.flatMap((r) => r.counts)) }
}

export const tokens = (value: number | null) => (value === null ? 'Not reported' : count(value))
const PURPOSE: Record<string, string> = { plan: 'Planning runs', chat: 'Answering in chat' }
export const purposeWord = (purpose: string) => PURPOSE[purpose] ?? humanize(purpose)
const MODEL_ERROR: Record<string, string> = { timeout: 'It took too long to answer', cut_off: 'Its answer was too long and was cut off', cancelled: 'We stopped waiting for it' }
export const modelError = (code: string) => MODEL_ERROR[code] ?? 'It could not be reached or returned an error'
