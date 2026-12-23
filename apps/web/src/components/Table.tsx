import { useMemo, useState, type ReactNode } from 'react'
import { Icon } from './Icon'

export interface Column<T> {
  key: string
  label: string
  render: (row: T) => ReactNode
  /** Present when the column can be sorted. */
  sort?: (row: T) => string | number
  numeric?: boolean
}

interface Sorting { key: string; descending: boolean }

export function Table<T>({ caption, columns, rows, rowKey, initialSort, empty = 'Nothing to show.', detail }: {
  caption: string; columns: Column<T>[]; rows: T[]; rowKey: (row: T, index: number) => string; initialSort?: Sorting; empty?: string
  /** Extra content under a row that a person has opened. */
  detail?: (row: T) => ReactNode
}) {
  const [sorting, setSorting] = useState<Sorting | undefined>(initialSort)
  const [open, setOpen] = useState<string | null>(null)
  const sorted = useMemo(() => {
    const by = columns.find((c) => c.key === sorting?.key)?.sort
    if (!by) return rows
    const direction = sorting?.descending ? -1 : 1
    return rows.toSorted((a, b) => {
      const [x, y] = [by(a), by(b)]
      return direction * (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y)))
    })
  }, [rows, columns, sorting])

  return (
    <div className="table-scroll" tabIndex={0} role="region" aria-label={caption}>
      <table>
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {columns.map((c) => {
              const active = sorting?.key === c.key
              return (
                <th key={c.key} scope="col" className={c.numeric ? 'num' : undefined}
                  aria-sort={active ? (sorting.descending ? 'descending' : 'ascending') : undefined}>
                  {c.sort ? (
                    <button type="button" className={active ? 'sort active' : 'sort'}
                      onClick={() => setSorting({ key: c.key, descending: active ? !sorting.descending : Boolean(c.numeric) })}>
                      {c.label}<span className={active && !sorting.descending ? 'flip' : undefined}><Icon name="down" size={12} /></span>
                    </button>
                  ) : c.label}
                </th>
              )
            })}
            {detail && <th scope="col"><span className="sr-only">Details</span></th>}
          </tr>
        </thead>
        <tbody>
          {sorted.length === 0 && <tr><td className="muted" colSpan={columns.length + (detail ? 1 : 0)}>{empty}</td></tr>}
          {sorted.map((row, i) => {
            const key = rowKey(row, i)
            const more = detail?.(row)
            return [
              <tr key={key}>
                {columns.map((c, n) => n === 0
                  ? <th key={c.key} scope="row">{c.render(row)}</th>
                  : <td key={c.key} className={c.numeric ? 'num' : undefined}>{c.render(row)}</td>)}
                {detail && (
                  <td className="num">
                    {more && (
                      <button type="button" className="btn icon-only quiet small" aria-expanded={open === key} aria-label="Details"
                        onClick={() => setOpen(open === key ? null : key)}>
                        <span className={open === key ? 'flip' : undefined}><Icon name="down" size={15} /></span>
                      </button>
                    )}
                  </td>
                )}
              </tr>,
              more && open === key && <tr key={`${key}-more`} className="detail"><td colSpan={columns.length + 1}>{more}</td></tr>,
            ]
          })}
        </tbody>
      </table>
    </div>
  )
}
