import { useState } from 'react'
import { Icon } from '../../components/Icon'
import { LOGICAL_TYPE } from '../../components/words'
import type { Types } from './roles'

export interface ControlProps { id: string; 'aria-describedby'?: string; 'aria-invalid'?: boolean }

export function ColumnSelect({ columns, types, value, onChange, none, first = [], ...props }: ControlProps & {
  columns: string[]; types: Types; value: string; onChange: (value: string) => void
  /** Text for choosing no column. */
  none: string
  /** Likely choices, listed before the rest. */
  first?: string[]
}) {
  const option = (c: string) => <option key={c} value={c}>{c}{types[c] && types[c] in LOGICAL_TYPE ? ` (${LOGICAL_TYPE[types[c]]!.toLowerCase()})` : ''}</option>
  return (
    <select {...props} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">{none}</option>
      {value && !columns.includes(value) && <option value={value}>{value} (not in this file)</option>}
      {first.length > 0 && first.length < columns.length
        ? <><optgroup label="Likely">{first.map(option)}</optgroup><optgroup label="Other columns">{columns.filter((c) => !first.includes(c)).map(option)}</optgroup></>
        : columns.map(option)}
    </select>
  )
}

/** Several short values. Enter, a comma or leaving the field adds one. */
export function TokenInput({ values, onChange, placeholder, ...props }: ControlProps & { values: string[]; onChange: (values: string[]) => void; placeholder?: string }) {
  const [text, setText] = useState('')
  const add = (typed: string) => {
    const fresh = typed.split(',').map((v) => v.trim()).filter((v, i, all) => v && all.indexOf(v) === i && !values.includes(v))
    if (fresh.length) onChange([...values, ...fresh])
    setText('')
  }
  return (
    <div className="tokens">
      {values.map((v) => (
        <span key={v} className="token"><span className="wrap">{v}</span>
          <button type="button" aria-label={`Remove ${v}`} onClick={() => onChange(values.filter((other) => other !== v))}><Icon name="close" size={13} /></button></span>
      ))}
      <input {...props} value={text} placeholder={values.length ? '' : placeholder} maxLength={120}
        onChange={(e) => (e.target.value.includes(',') ? add(e.target.value) : setText(e.target.value))} onBlur={() => add(text)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') { e.preventDefault(); add(text) }
          if (e.key === 'Backspace' && !text && values.length) onChange(values.slice(0, -1))
        }} />
    </div>
  )
}
