import { useState } from 'react'
import { Field, FieldError } from '../../components/ui'
import { without } from './editor'
import { optionWord, paramText, rangeWord, readNumber, showNumber, type ParamField } from './schema'

interface Props { field: ParamField; value: unknown; error?: string; columns: string[]; disabled: boolean; onChange: (value: unknown) => void }

/** One setting, drawn from its schema. Leaving a setting alone keeps the default, which the form names. */
export function ParamInput(props: Props) {
  const { field, value, error, columns, disabled, onChange } = props
  switch (field.kind) {
    case 'boolean': return (
      <div className="field">
        <label className="check-row">
          <input type="checkbox" checked={Boolean(value ?? field.initial)} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />{field.label}
        </label>
        {field.hint && <p className="hint">{field.hint}</p>}
        {error && <FieldError>{error}</FieldError>}
      </div>
    )
    case 'choice': return (
      <Field label={field.label} hint={field.hint} error={error}>
        {(p) => (
          <select {...p} value={String(value ?? field.initial ?? '')} disabled={disabled} onChange={(e) => onChange(e.target.value)}>
            {value === undefined && field.initial === undefined && <option value="">Choose</option>}
            {field.options.map((o) => <option key={o} value={o}>{optionWord(o)}</option>)}
          </select>
        )}
      </Field>
    )
    case 'choices': return <Choices {...props} />
    case 'number': case 'integer': return <NumberInput key={String(value)} {...props} />
    case 'column': return (
      <Field label={field.label} hint={columns.length ? field.hint : 'Choose a dataset to check against to pick from its columns.'} error={error}>
        {(p) => columns.length ? (
          <select {...p} value={String(value ?? '')} disabled={disabled} onChange={(e) => onChange(e.target.value || undefined)}>
            <option value="">From the run setup</option>
            {typeof value === 'string' && value && !columns.includes(value) && <option value={value}>{value} (not in this dataset)</option>}
            {columns.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
        ) : <TextInput key={String(value)} id={p.id} describedBy={p['aria-describedby']} value={value} disabled={disabled} placeholder="From the run setup" onChange={onChange} />}
      </Field>
    )
    case 'column_map': return <ColumnMap {...props} />
    case 'text': return (
      <Field label={field.label} hint={field.hint} error={error}>
        {(p) => <TextInput key={String(value)} id={p.id} describedBy={p['aria-describedby']} value={value} disabled={disabled} placeholder={paramText(field, field.initial)} onChange={onChange} />}
      </Field>
    )
  }
}

/** Text settings apply on leaving the box or pressing Enter, so one change is one step to undo. */
function TextInput({ id, describedBy, value, disabled, placeholder, onChange }: {
  id: string; describedBy?: string; value: unknown; disabled: boolean; placeholder: string; onChange: (value: unknown) => void
}) {
  const [text, setText] = useState(String(value ?? ''))
  const apply = () => { if (text !== String(value ?? '')) onChange(text.trim() || undefined) }
  return (
    <input id={id} aria-describedby={describedBy} value={text} disabled={disabled} placeholder={placeholder} maxLength={200}
      onChange={(e) => setText(e.target.value)} onBlur={apply} onKeyDown={(e) => { if (e.key === 'Enter') apply() }} />
  )
}

function NumberInput({ field, value, error, disabled, onChange }: Props) {
  const [text, setText] = useState(showNumber(field, value))
  const read = readNumber(field, text)
  const range = rangeWord(field)
  const apply = () => { if (!read.error && read.value !== value) onChange(read.value) }
  return (
    <Field label={field.share ? `${field.label} (%)` : field.label} error={read.error ? `Not applied yet. ${read.error}` : error}
      hint={<>{field.hint} {`${range.charAt(0).toUpperCase()}${range.slice(1)}.`}</>}>
      {(p) => (
        <input {...p} inputMode="decimal" value={text} disabled={disabled} placeholder={showNumber(field, field.initial)}
          onChange={(e) => setText(e.target.value)} onBlur={apply} onKeyDown={(e) => { if (e.key === 'Enter') apply() }} />
      )}
    </Field>
  )
}

function Choices({ field, value, error, disabled, onChange }: Props) {
  // Without a value of its own the stage uses every option it has room for.
  const chosen = Array.isArray(value) ? value.map(String) : Array.isArray(field.initial) ? field.initial.map(String) : field.options
  return (
    <fieldset className="field" disabled={disabled}>
      <legend className="legend">{field.label}</legend>
      {field.hint && <p className="hint">{field.hint}</p>}
      <div>
        {field.options.map((o) => (
          <label className="check-row" key={o}>
            <input type="checkbox" checked={chosen.includes(o)}
              onChange={(e) => onChange(field.options.filter((x) => (x === o ? e.target.checked : chosen.includes(x))))} />{optionWord(o)}
          </label>
        ))}
      </div>
      {error && <FieldError>{error}</FieldError>}
    </fieldset>
  )
}

function ColumnMap({ field, value, error, columns, disabled, onChange }: Props) {
  const [typed, setTyped] = useState('')
  const map = (typeof value === 'object' && value !== null ? value : {}) as Record<string, string>
  const rest = columns.filter((c) => !(c in map))
  const add = (column: string) => { if (column && field.options[0]) { onChange({ ...map, [column]: field.options[0] }); setTyped('') } }
  return (
    <fieldset className="field" disabled={disabled}>
      <legend className="legend">{field.label}</legend>
      {field.hint && <p className="hint">{field.hint}</p>}
      {Object.entries(map).map(([column, option]) => (
        <div className="wf-map" key={column}>
          <span className="wrap">{column}</span>
          <select aria-label={`${field.label} for ${column}`} value={option} onChange={(e) => onChange({ ...map, [column]: e.target.value })}>
            {field.options.map((o) => <option key={o} value={o}>{optionWord(o)}</option>)}
          </select>
          <button type="button" className="link" aria-label={`Remove ${column}`} onClick={() => onChange(without(map, column))}>Remove</button>
        </div>
      ))}
      {columns.length ? rest.length > 0 && !disabled && (
        <select aria-label={`Add a column to ${field.label.toLowerCase()}`} value="" onChange={(e) => add(e.target.value)}>
          <option value="">Add a column</option>
          {rest.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
      ) : !disabled && (
        <div className="wf-map">
          <input aria-label={`Column name to add to ${field.label.toLowerCase()}`} placeholder="Column name" value={typed} maxLength={200} onChange={(e) => setTyped(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); add(typed.trim()) } }} />
          <button type="button" className="btn small" disabled={!typed.trim()} onClick={() => add(typed.trim())}>Add</button>
        </div>
      )}
      {error && <FieldError>{error}</FieldError>}
    </fieldset>
  )
}
