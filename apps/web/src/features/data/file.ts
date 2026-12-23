import type { Capabilities } from '../../api/types'
import { bytes } from '../../components/format'

const names = ({ formats }: Capabilities) => formats.map((f) => f.label).join(', ').replace(/, ([^,]*)$/, ' or $1')

/** Say what is wrong with a file before sending it. The server checks again. */
export function fileProblem(file: Pick<File, 'name' | 'size'>, capabilities: Capabilities): string | null {
  const { formats, limits } = capabilities
  const name = file.name.toLowerCase()
  if (!formats.some((f) => f.extensions.some((e) => name.endsWith(e)))) {
    if (/\.(xls[mb]|xltm|xlam|ods|fods|numbers)$/.test(name)) return `“${file.name}” is a spreadsheet type that is not accepted. Save it as .xlsx and choose that file.`
    if (/\.(gz|zst|bz2)$/.test(name)) return `“${file.name}” does not say what is inside. Only text tables can be compressed, with a name such as table.csv.gz.`
    return `“${file.name}” is not a supported type. Use ${names(capabilities)}.`
  }
  if (file.size === 0) return `“${file.name}” is empty. Choose a file with a header and at least one row.`
  if (file.size > limits.max_upload_bytes) return `“${file.name}” is ${bytes(file.size)}. The limit is ${bytes(limits.max_upload_bytes)}. Split it, or save it as Parquet, which is smaller.`
  return null
}

/** File pickers match only the last part of a name, so .csv.gz is offered as .gz. */
export const pickerTypes = ({ formats }: Capabilities) =>
  [...new Set(formats.flatMap((f) => f.extensions.map((e) => e.slice(e.lastIndexOf('.')))))].join(',')

export const supportLine = (capabilities: Capabilities) => `${names(capabilities)}, up to ${bytes(capabilities.limits.max_upload_bytes)}`
