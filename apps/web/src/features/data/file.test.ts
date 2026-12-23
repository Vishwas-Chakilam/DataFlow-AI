import { describe, expect, it } from 'vitest'
import type { Capabilities } from '../../api/types'
import { fileProblem, pickerTypes, supportLine } from './file'

const capabilities = {
  formats: [{ format: 'csv', label: 'CSV', extensions: ['.csv', '.csv.gz'] }, { format: 'jsonl', label: 'JSON Lines', extensions: ['.jsonl', '.ndjson'] }, { format: 'parquet', label: 'Parquet', extensions: ['.parquet'] }],
  limits: { max_upload_bytes: 1048576 },
} as Capabilities

describe('choosing a file', () => {
  it('accepts supported types in any case', () => {
    expect(fileProblem({ name: 'A.CSV', size: 10 }, capabilities)).toBeNull()
    expect(fileProblem({ name: 'a.ndjson', size: 1048576 }, capabilities)).toBeNull()
    expect(fileProblem({ name: 'a.CSV.gz', size: 10 }, capabilities)).toBeNull()
  })
  it('explains other types, empty files and large files', () => {
    expect(fileProblem({ name: 'a.xlsm', size: 10 }, capabilities)).toMatch(/Save it as .xlsx/)
    expect(fileProblem({ name: 'a.gz', size: 10 }, capabilities)).toMatch(/does not say what is inside/)
    expect(fileProblem({ name: 'a.pdf', size: 10 }, capabilities)).toMatch(/Use CSV, JSON Lines or Parquet/)
    expect(fileProblem({ name: 'a.csv', size: 0 }, capabilities)).toMatch(/empty/)
    expect(fileProblem({ name: 'a.csv', size: 2097152 }, capabilities)).toMatch(/2 MB.*limit is 1 MB/)
  })
  it('states what is supported', () => {
    expect(pickerTypes(capabilities)).toBe('.csv,.gz,.jsonl,.ndjson,.parquet')
    expect(supportLine(capabilities)).toBe('CSV, JSON Lines or Parquet, up to 1 MB')
  })
})
