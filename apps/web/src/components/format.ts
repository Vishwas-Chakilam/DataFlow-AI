const integer = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 })
const dateTime = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' })
const monthYear = new Intl.DateTimeFormat('en-GB', { month: 'short', year: 'numeric', timeZone: 'UTC' })
const day = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })

export const count = (value: number) => integer.format(value)

export const plural = (value: number, one: string, many = `${one}s`) => `${count(value)} ${value === 1 ? one : many}`

/** Three significant digits for small numbers, whole numbers for large ones. */
export function decimal(value: number): string {
  if (!Number.isFinite(value)) return '–'
  if (Number.isInteger(value)) return count(value)
  const size = Math.abs(value)
  if (size >= 1000) return count(value)
  if (size > 0 && size < 0.0001) return value.toExponential(1).replace('-', '−').replace('+', '')
  return value.toLocaleString('en-US', { maximumSignificantDigits: 3 })
}

const cents = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })
const short = new Intl.NumberFormat('en-US', { notation: 'compact', maximumSignificantDigits: 3 })

/** For tables and hover text, where people check a figure: cents are kept, unlike in `decimal`. */
export const precise = (value: number) => (Number.isFinite(value) && Math.abs(value) >= 1 && Math.abs(value) < 1e15 ? cents.format(value).replace('-', '−') : decimal(value).replace(/^-/, '−'))

/** For labels beside a mark: 2,241,300 -> 2.24M */
export const compact = (value: number) => (Math.abs(value) < 1000 || Math.abs(value) >= 1e15 ? decimal(value) : short.format(value)).replace(/^-/, '−')

/** Never rounds a real share to 0% or an incomplete one to 100%. */
export function percent(part: number, whole = 1): string {
  if (!whole) return '–'
  const share = (100 * part) / whole
  if (share > 0 && share < 0.1) return '<0.1%'
  if (share < 100 && share > 99.9) return '>99.9%'
  return `${share.toLocaleString('en-US', { maximumFractionDigits: share < 10 && !Number.isInteger(share) ? 1 : share > 99 ? 1 : 0 })}%`
}

export function bytes(value: number): string {
  if (value < 1024) return `${value} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let size = value / 1024
  let unit = 0
  while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit += 1 }
  return `${size.toLocaleString('en-US', { maximumFractionDigits: size < 10 ? 1 : 0 })} ${units[unit]}`
}

export function duration(seconds: number): string {
  if (seconds < 0) return '0 s'
  if (seconds < 10) return `${seconds.toLocaleString('en-US', { maximumFractionDigits: 1 })} s`
  const whole = Math.round(seconds)
  if (whole < 60) return `${whole} s`
  if (whole < 3600) return `${Math.floor(whole / 60)} min ${String(whole % 60).padStart(2, '0')} s`
  if (whole < 86400) return `${Math.floor(whole / 3600)} h ${String(Math.floor((whole % 3600) / 60)).padStart(2, '0')} min`
  return plural(Math.floor(whole / 86400), 'day')
}

export const secondsBetween = (start: string, end: string) => (Date.parse(end) - Date.parse(start)) / 1000

export const when = (iso: string) => dateTime.format(new Date(iso))
export const calendarDay = (iso: string) => day.format(new Date(iso))
export const month = (iso: string) => monthYear.format(new Date(iso))

export function ago(iso: string, now = Date.now()): string {
  const seconds = (now - Date.parse(iso)) / 1000
  if (seconds < 45) return 'just now'
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))} min ago`
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`
  if (seconds < 7 * 86400) return `${plural(Math.round(seconds / 86400), 'day')} ago`
  return when(iso)
}

/** "held_back_rows" -> "Held back rows" */
export function humanize(code: string): string {
  const text = code.replace(/[_.]+/g, ' ').trim()
  return text.charAt(0).toUpperCase() + text.slice(1)
}

const SHARE = /(_fraction|_share)$|^limit$/

/** One measured fact as text. Counts, shares and lists read as such, whatever the server sent. */
export function factValue(key: string, value: unknown): string {
  if (value === null || value === undefined) return 'None'
  if (typeof value === 'number') return SHARE.test(key) && value <= 1 ? percent(value) : decimal(value)
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (Array.isArray(value)) return value.length ? value.map((v) => factValue('', v)).join(', ') : 'None'
  if (typeof value === 'object') return Object.entries(value).map(([k, v]) => `${k}: ${factValue('', v)}`).join(', ')
  return String(value)
}
