import { plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Field, FieldError, Note, Segmented } from '../../components/ui'
import { LOGICAL_TYPE } from '../../components/words'
import { errorAt } from './form'
import { ColumnSelect, TokenInput } from './inputs'
import { fieldWarning, isDate, knownFields, type Objective, type Types } from './roles'

export function ObjectiveForm({ objective: o, onChange, columns, types, errors }: {
  objective: Objective; onChange: (objective: Objective) => void; columns: string[]; types: Types; errors: Record<string, string>
}) {
  const set = (patch: Partial<Objective>) => onChange({ ...o, ...patch })
  const at = (field: string) => errorAt(errors, `prediction_contract.${field}`)
  const dates = columns.filter((c) => isDate(types[c]))
  const candidates = columns.filter((c) => c !== o.target)
  const undecided = candidates.filter((c) => !o.known[c])
  const calm = undecided.filter((c) => !fieldWarning(c, types[c], o.target))
  const known = knownFields(o, columns)
  return (
    <div className="objective">
      {errors.prediction_contract && <Note tone="attention" icon="alert">{errors.prediction_contract}</Note>}
      <Segmented name="task" legend="What kind of outcome is it?" value={o.task} onChange={(task) => set({ task })}
        options={[{ value: 'binary', label: 'Yes or no' }, { value: 'regression', label: 'An amount' }]} />
      <div className="grid-2">
        <Field label="Outcome to predict" error={at('target_column')} hint="The column that holds the answer for past records.">
          {(p) => <ColumnSelect {...p} columns={columns} types={types} value={o.target} none="Choose a column" onChange={(target) => set({ target })}
            first={columns.filter((c) => (o.task === 'binary' ? types[c] === 'boolean' : types[c] === 'number' || types[c] === 'integer'))} />}
        </Field>
        <Field label="One prediction is about" error={at('prediction_unit')} hint="Name one record in plain words.">
          {(p) => <input {...p} value={o.unit} maxLength={120} placeholder="one issued invoice" onChange={(e) => set({ unit: e.target.value })} />}
        </Field>
        {o.task === 'binary' && <>
          <Field label="Value that means yes" error={at('positive_label')} hint="Type it as it appears in the file. Capital letters do not matter.">
            {(p) => <input {...p} value={o.positive} maxLength={120} placeholder="yes" onChange={(e) => set({ positive: e.target.value })} />}
          </Field>
          <Field label="Values that mean no" error={at('negative_labels')}
            hint="Needed when the column has more than two values. Anything you do not list, such as pending or disputed, is left out of training.">
            {(p) => <TokenInput {...p} values={o.negative} placeholder="no" onChange={(negative) => set({ negative })} />}
          </Field>
        </>}
        <Field label="When the prediction is made" error={at('prediction_time_column')} hint="The newest records by this date are kept aside to test the model.">
          {(p) => <ColumnSelect {...p} columns={columns} types={types} value={o.time} none="Choose a date column" first={dates} onChange={(time) => set({ time })} />}
        </Field>
        <Field label="Days until the outcome is known" optional error={at('horizon_days')} hint="Records too recent to have a settled outcome at the test date are left out of training.">
          {(p) => <input {...p} inputMode="numeric" value={o.horizon} placeholder="90" onChange={(e) => set({ horizon: e.target.value })} />}
        </Field>
      </div>

      <fieldset className="known">
        <legend className="legend">Fields known at that moment</legend>
        <p className="hint">Only fields you mark as known are used. A field filled in later would make the model look good now and fail in use.</p>
        <div className="known-summary">
          <span role="status">{plural(known.length, 'field')} known, {undecided.length} undecided and left out</span>
          {calm.length > 0 && o.target && (
            <button type="button" className="btn small" onClick={() => set({ known: { ...o.known, ...Object.fromEntries(calm.map((c) => [c, 'known' as const])) } })}>
              Mark the {calm.length === 1 ? 'one' : calm.length} without a warning as known
            </button>
          )}
        </div>
        {at('feature_columns') && <FieldError>{at('feature_columns')}</FieldError>}
        <ul>
          {candidates.map((c) => {
            const warning = fieldWarning(c, types[c], o.target)
            return (
              <li key={c}>
                <div>
                  <p><strong className="wrap">{c}</strong> <span className="muted">{LOGICAL_TYPE[types[c] ?? ''] ?? 'Type not clear yet'}</span></p>
                  {warning && <p className={o.known[c] === 'known' ? 'field-warning tone-attention' : 'field-warning muted'}><Icon name="alert" size={14} />{warning}</p>}
                </div>
                <Segmented name={`known-${c}`} legend={`Is ${c} known at prediction time?`} hideLegend value={o.known[c] ?? null}
                  options={[{ value: 'known', label: 'Known' }, { value: 'not_known', label: 'Not known' }]} onChange={(value) => set({ known: { ...o.known, [c]: value } })} />
              </li>
            )
          })}
        </ul>
      </fieldset>

      <div className="grid-2">
        <Field label="Related records share" optional error={at('group_column')} hint="For example a customer. Their records stay together when candidates are compared.">
          {(p) => <ColumnSelect {...p} columns={candidates} types={types} value={o.group} none="No group column" first={candidates.filter((c) => types[c] === 'identifier')} onChange={(group) => set({ group })} />}
        </Field>
        {o.task === 'binary' && (
          <fieldset className="costs">
            <legend className="legend">Which mistake is worse?</legend>
            <p className="hint">Only the ratio matters. It sets how cautious the yes or no decision is.</p>
            <div>
              <Field label={`Missing a ${o.positive.trim() ? `“${o.positive.trim()}”` : 'yes'}`} error={at('cost_false_negative')}>
                {(p) => <input {...p} inputMode="decimal" value={o.missCost} onChange={(e) => set({ missCost: e.target.value })} />}
              </Field>
              <Field label="A false alarm" error={at('cost_false_positive')}>
                {(p) => <input {...p} inputMode="decimal" value={o.alarmCost} onChange={(e) => set({ alarmCost: e.target.value })} />}
              </Field>
            </div>
          </fieldset>
        )}
      </div>
    </div>
  )
}
