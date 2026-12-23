import type { CatalogTable, Connection, Firing, ImportSource, Schedule, Trigger } from '../../api/types'
import { plural, when } from '../../components/format'
import type { Label } from '../../components/words'

export type Kind = Connection['kind']
interface KindInfo { label: string; port: number; database: string; databaseHint?: string; username: string; usernameHint?: string; password: string; passwordHint?: string }

export const KINDS: Record<Kind, KindInfo> = {
  postgresql: { label: 'PostgreSQL', port: 5432, database: 'Database', username: 'User', password: 'Password' },
  mysql: { label: 'MySQL or MariaDB', port: 3306, database: 'Database', username: 'User', password: 'Password' },
  mongodb: { label: 'MongoDB', port: 27017, database: 'Database', username: 'User', password: 'Password' },
  s3: { label: 'S3-compatible bucket', port: 443, database: 'Bucket', username: 'Access key ID', password: 'Secret access key' },
  web: {
    label: 'Web address (file or JSON service)', port: 443, database: 'Start of the path', databaseHint: 'Such as /api/v1. Each import adds the rest.',
    username: 'Header name', usernameHint: 'Only if the service needs a key, such as Authorization or X-API-Key.',
    password: 'Header value', passwordHint: 'The whole value, such as Bearer followed by the token.',
  },
}
/** The least an account needs, to paste into the customer's own tool. */
export function grantFor(kind: Kind, database: string): string {
  const name = /^[A-Za-z0-9_-]+$/.test(database) ? database : 'your_database'
  switch (kind) {
    case 'postgresql': return `CREATE ROLE dataflow_reader LOGIN PASSWORD 'choose-a-password';\nGRANT CONNECT ON DATABASE "${name}" TO dataflow_reader;\nGRANT USAGE ON SCHEMA public TO dataflow_reader;\nGRANT SELECT ON ALL TABLES IN SCHEMA public TO dataflow_reader;`
    case 'mysql': return `CREATE USER 'dataflow_reader'@'%' IDENTIFIED BY 'choose-a-password';\nGRANT SELECT ON \`${name}\`.* TO 'dataflow_reader'@'%';`
    case 'mongodb': return `use ${name}\ndb.createUser({ user: "dataflow_reader", pwd: "choose-a-password", roles: [{ role: "read", db: "${name}" }] })`
    case 's3': return JSON.stringify({ Version: '2012-10-17', Statement: [
      { Effect: 'Allow', Action: 's3:ListBucket', Resource: `arn:aws:s3:::${name}` }, { Effect: 'Allow', Action: 's3:GetObject', Resource: `arn:aws:s3:::${name}/*` }] }, null, 2)
    case 'web': return ''
  }
}
export const isTabular = (kind: Kind) => kind !== 's3' && kind !== 'web'

export const CHECK: Record<NonNullable<Connection['check_status']>, Label> = {
  running: { word: 'Testing', tone: 'active', icon: 'ring' },
  ok: { word: 'Works', tone: 'good', icon: 'done' },
  failed: { word: 'Does not work', tone: 'problem', icon: 'failed' },
}

export const IMPORT: Record<NonNullable<ImportSource['last_import']>['status'], Label> = {
  queued: { word: 'Waiting', tone: 'neutral', icon: 'clock' },
  running: { word: 'Importing', tone: 'active', icon: 'ring' },
  imported: { word: 'Imported', tone: 'good', icon: 'done' },
  unchanged: { word: 'Nothing new', tone: 'neutral', icon: 'check' },
  failed: { word: 'Failed', tone: 'problem', icon: 'failed' },
}

export const FIRING: Record<Firing['status'], Label> = {
  queued: { word: 'Getting the data', tone: 'active', icon: 'ring' },
  running: { word: 'Running', tone: 'active', icon: 'ring' },
  succeeded: { word: 'Finished', tone: 'good', icon: 'done' },
  failed: { word: 'Failed', tone: 'problem', icon: 'failed' },
  stopped: { word: 'Stopped', tone: 'neutral', icon: 'stop' },
  skipped: { word: 'Skipped', tone: 'attention', icon: 'skip' },
  no_new_data: { word: 'No new data', tone: 'neutral', icon: 'check' },
}
export const CAUSE: Record<Firing['cause'], string> = { schedule: 'On schedule', arrival: 'Looked for new data', api: 'Called by another system', manual: 'Started by a person' }

/** What a person pasted as a server: a whole address or host:port also works. */
export function splitServer(text: string): { host: string; port?: number } {
  const plain = text.trim().replace(/^[a-z][a-z0-9+.-]*:\/\//i, '').replace(/[/?#].*$/, '').replace(/^.*@/, '')
  const match = /^(?:\[([^\]]+)\]|([^:]+))(?::(\d{1,5}))?$/.exec(plain)
  if (!match) return { host: plain }
  return { host: (match[1] ?? match[2])!.toLowerCase(), ...(match[3] && { port: Number(match[3]) }) }
}

export const isLocal = (host: string) => host === 'localhost' || host.startsWith('127.') || host === '::1'

export function findTables(tables: CatalogTable[], text: string): CatalogTable[] {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean)
  return tables.filter((t) => words.every((w) => `${t.schema_name}.${t.table}`.toLowerCase().includes(w)))
}

const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
export const WEEKDAYS = DAYS.map((label, value) => ({ value, label }))
const clock = (s: Schedule) => `${String(s.hour ?? 0).padStart(2, '0')}:${String(s.minute ?? 0).padStart(2, '0')}`

export function scheduleWord(s: Schedule): string {
  const zone = s.time_zone && s.time_zone !== 'UTC' ? ` (${s.time_zone.replaceAll('_', ' ')})` : ' (UTC)'
  if (s.every === 'hour') return `Every hour at ${s.minute ?? 0} minutes past`
  if (s.every === 'day') return `Every day at ${clock(s)}${zone}`
  if (s.every === 'week') return `Every ${DAYS[s.weekday ?? 1]} at ${clock(s)}${zone}`
  return `By the rule ${s.cron}${zone}`
}

const CHECKS: Record<string, 15 | 30 | 60> = { '*/15 * * * *': 15, '*/30 * * * *': 30, '0 * * * *': 60 }
export const checkMinutes = (s: Schedule | null) => CHECKS[s?.cron ?? ''] ?? 60

export function triggerWord(t: Trigger): string {
  if (t.kind === 'api') return t.has_token ? 'When another system calls' : 'When another system calls, but it has no token now'
  if (t.kind === 'schedule' && t.schedule) return scheduleWord(t.schedule)
  return t.schedule ? `When there is new data, looked for every ${checkMinutes(t.schedule)} minutes` : 'When a new version of the file arrives'
}

export function workWord(t: Trigger): string {
  const data = t.data_name ? ` ${t.data_name}` : ''
  if (t.workflow_name) return `Runs the workflow ${t.workflow_name}, revision ${t.workflow_revision ?? '–'}, on${data || ' its data'}`
  return t.setup_run_id ? `Repeats the analysis of${data || ' its data'}` : `Imports${data || ' its data'}, without an analysis`
}

export const nextWord = (t: Trigger) => (t.next_run_at ? `Next: ${when(t.next_run_at)}` : '')

export function firingWord(f: Firing): string {
  return [CAUSE[f.cause], f.repeats > 1 && plural(f.repeats, 'check'), f.reason].filter(Boolean).join('. ')
}

export function timeZones(): string[] {
  const all = typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : []
  return ['UTC', ...all.filter((z) => z !== 'UTC')]
}
export const myTimeZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'

export const allReadable = (table: CatalogTable) => table.columns.filter((c) => c.readable).map((c) => c.name)

/** The first name that is not taken: orders, orders 2, orders 3. */
export function freeName(wanted: string, taken: string[]): string {
  let name = wanted
  for (let i = 2; taken.includes(name); i += 1) name = `${wanted} ${i}`
  return name
}
