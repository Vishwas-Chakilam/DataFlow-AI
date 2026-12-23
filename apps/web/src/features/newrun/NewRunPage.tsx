import { useQuery } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'
import { newId } from '../../api/client'
import { diagnosticsOf, fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import type { DatasetVersion, Run, Template } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, plural } from '../../components/format'
import { Empty, ErrorNote, Field, Load, Note, PageHead, Segmented, Skeleton, Status } from '../../components/ui'
import { canEdit, DATASET_STATUS } from '../../components/words'
import { useStartRun } from '../data/startRun'
import { UploadZone } from '../data/UploadZone'
import '../data/data.css'
import { errorAt, formErrors, formFromRun, missingColumns, newForm, replaceColumn, toRequest, type DateOrder, type RunForm } from './form'
import { ColumnSelect } from './inputs'
import { SkillPicker } from './SkillPicker'
import { ObjectiveForm } from './ObjectiveForm'
import { eventIdCandidates, isDate } from './roles'
import './newrun.css'

const DEFAULT_BUDGET = { max_seconds: 900, max_memory_mb: 1536, max_trials: 8 }

export function NewRunPage() {
  const { projectId = '' } = useParams()
  const [params] = useSearchParams()
  const { role } = useSession()
  const from = params.get('from')
  const datasets = useQuery(queries.datasets(projectId))
  const templates = useQuery(queries.templates())
  const earlier = useQuery({ ...queries.run(from ?? ''), enabled: Boolean(from) })

  if (!canEdit(role)) return <div className="page"><Empty icon="lock" title="Your role cannot start runs" action={<Link className="btn" to={`/projects/${projectId}`}>Back to the data</Link>}>Everyone except viewers can. You can still open every run and its results.</Empty></div>
  return (
    <div className="page setup">
      <title>New run · DataFlowAI</title>
      <Load query={datasets}>
        {(versions) => templates.isPending || (from && earlier.isPending) ? <Skeleton rows={6} height={34} /> : <>
          {from && earlier.isError && <ErrorNote title="The earlier run could not be loaded, so nothing was filled in." error={earlier.error} />}
          <Setup key={from ?? 'new'} projectId={projectId} versions={versions} templates={templates.data ?? []} earlier={earlier.data}
            chosen={params.get('dataset') ?? ''} workflow={params.get('workflow') ?? ''} />
        </>}
      </Load>
    </div>
  )
}

function Step({ number, title, hint, children }: { number: number; title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="step" aria-labelledby={`step-${number}`}>
      <span className="step-number" aria-hidden="true">0{number}</span>
      <div><h2 id={`step-${number}`}>{title}</h2>{hint && <p className="hint">{hint}</p>}<div className="step-body">{children}</div></div>
    </section>
  )
}

/** The newest file that can be used. Repeating a run is for another file, so its own file is not offered first. */
function firstChoice(versions: DatasetVersion[], chosen: string, earlier?: Run): string {
  const usable = versions.filter((v) => v.status === 'ready' && v.id !== earlier?.dataset_version_id)
  if (versions.some((v) => v.id === chosen)) return chosen
  if (!earlier) return usable[0]?.id ?? ''
  const since = usable.filter((v) => v.created_at > earlier.created_at)
  return (since.find((v) => v.dataset_name === earlier.dataset_name) ?? since[0])?.id ?? ''
}

function Setup({ projectId, versions, templates, earlier, chosen, workflow }: {
  projectId: string; versions: DatasetVersion[]; templates: Template[]; earlier?: Run; chosen: string; workflow: string
}) {
  const session = useSession()
  const max = session.policy.max_budget ?? DEFAULT_BUDGET
  const [versionId, setVersionId] = useState(() => firstChoice(versions, chosen, earlier))
  const [form, setForm] = useState<RunForm>(() => earlier ? formFromRun(earlier) : newForm({
    max_seconds: Math.min(DEFAULT_BUDGET.max_seconds, max.max_seconds), max_memory_mb: Math.min(DEFAULT_BUDGET.max_memory_mb, max.max_memory_mb), max_trials: Math.min(DEFAULT_BUDGET.max_trials, max.max_trials),
  }, workflow))
  const [compare, setCompare] = useState(true)
  const [checked, setChecked] = useState(false)
  const [requestKey, setRequestKey] = useState(newId)
  const start = useStartRun()

  // A changed setup is a new request; repeating the same one must return the same run.
  const change = (next: RunForm) => { setForm(next); setRequestKey(newId()); if (start.isError) start.reset() }
  const set = (patch: Partial<RunForm>) => change({ ...form, ...patch })
  const pick = (id: string) => { setVersionId(id); setRequestKey(newId()); start.reset() }

  const version = versions.find((v) => v.id === versionId)
  const ready = version?.status === 'ready'
  const columns = version?.inspection?.columns ?? []
  const types = version?.inspection?.guessed_types ?? {}
  const missing = ready ? missingColumns(form, columns) : []
  const mine = formErrors(form, columns, max)
  const errors = checked ? { ...fieldErrors(start.error), ...mine } : fieldErrors(start.error)
  const diagnostics = diagnosticsOf(start.error).filter((d) => d.severity === 'error')
  const needsGoal = diagnostics.filter((d) => d.code === 'NO_PREDICTION_CONTRACT' || d.code === 'GROUP_REQUIRED')
  const inPlan = diagnostics.filter((d) => !needsGoal.includes(d))
  const placed = Object.keys(errors).length > 0 || diagnostics.length > 0
  const revisions = templates.flatMap((t) => t.revisions.map((r) => ({ ...r, template: t })))
  const revision = revisions.find((r) => r.id === form.workflow)
  const dates = columns.filter((c) => isDate(types[c]))
  const numbers = columns.filter((c) => types[c] === 'number' || types[c] === 'integer')
  const full = session.active_runs >= session.quota_active_runs
  const comparable = earlier && (earlier.status === 'completed' || earlier.status === 'completed_partial') ? earlier : undefined

  const showFirstProblem = () => requestAnimationFrame(() => {
    const first = document.querySelector<HTMLElement>('.setup [aria-invalid="true"], .setup .match select, .setup .field-error')
    first?.closest('details')?.setAttribute('open', '')
    first?.scrollIntoView({ block: 'center' })
    first?.focus({ preventScroll: true })
  })
  const submit = () => {
    setChecked(true)
    if (!ready || missing.length || Object.keys(mine).length) { showFirstProblem(); return }
    start.mutate({ ...toRequest(form, columns, versionId, compare && comparable ? comparable.id : null), request_key: requestKey }, { onError: showFirstProblem })
  }

  return <>
    <PageHead title={earlier ? 'Run again on a new file' : 'New run'}
      lead={earlier ? `The setup comes from the run of ${earlier.dataset_name}, version ${earlier.dataset_version}. Change anything that is different now.` : 'Everything after the first step is optional.'}>
      {!earlier && <button type="button" className="btn" disabled={!ready || start.isPending} onClick={() => start.mutate({ dataset_version_id: versionId, request_key: requestKey })}>Describe without setup</button>}
    </PageHead>
    {full && <Note tone="attention" icon="clock">Your organization already has {plural(session.quota_active_runs, 'active run')}, which is the limit. Wait for one to finish, or stop one.</Note>}

    <Step number={1} title={earlier ? 'Choose the new file' : 'Choose the data'}>
      {versions.some((v) => v.status !== 'deleted') && (
        <Field label="File" error={checked && !version ? 'Choose a file, or upload one below.' : undefined}>
          {(p) => (
            <select {...p} value={versionId} onChange={(e) => pick(e.target.value)}>
              <option value="">Choose a file</option>
              {versions.filter((v) => v.status !== 'deleted').map((v) => (
                <option key={v.id} value={v.id} disabled={v.status === 'rejected'}>{v.dataset_name}, version {v.number}, {v.status === 'ready' ? `added ${ago(v.created_at)}` : DATASET_STATUS[v.status].word.toLowerCase()}{v.id === earlier?.dataset_version_id ? ' (used by the earlier run)' : ''}</option>
              ))}
            </select>
          )}
        </Field>
      )}
      {version && !ready && <p role="status"><Status label={DATASET_STATUS[version.status]} /> {version.error_message}</p>}
      <UploadZone projectId={projectId} compact onUploaded={(v) => pick(v.id)} />
      {comparable && <label className="check-row"><input type="checkbox" checked={compare} onChange={(e) => { setCompare(e.target.checked); setRequestKey(newId()) }} />Compare the results with the earlier run</label>}
      {missing.length > 0 && (
        <div className="match">
          <Note tone="attention" icon="alert"><strong>{plural(missing.length, 'column')} used by this setup {missing.length === 1 ? 'is' : 'are'} not in this file.</strong> Choose what to use instead, or leave {missing.length === 1 ? 'it' : 'them'} out.</Note>
          {missing.map(({ column, uses }) => (
            <div key={column} className="match-row">
              <Field label={<span className="wrap">{column}</span>} hint={`Used as ${uses.join(' and ')}`}>
                {(p) => <ColumnSelect {...p} columns={columns} types={types} value="" none="Use instead" onChange={(to) => { if (to) change(replaceColumn(form, column, to)) }} />}
              </Field>
              <button type="button" className="btn" onClick={() => change(replaceColumn(form, column, null))}>Leave out</button>
            </div>
          ))}
        </div>
      )}
    </Step>

    {ready && <>
      <Step number={2} title="Say what one event is" hint="Optional. Without this, repeated rows are counted but never merged, because two equal rows could be two real events.">
        <div className="grid-2">
          <Field label="Column that identifies one event" optional error={errorAt(errors, 'data_contract.event_id_column')} hint="Exact repeats are merged. Records that share an ID but disagree are held back.">
            {(p) => <ColumnSelect {...p} columns={columns} types={types} value={form.eventId} none="Not declared" first={eventIdCandidates(columns, types)} onChange={(eventId) => set({ eventId })} />}
          </Field>
          <Field label="Column that orders repeats" optional error={errorAt(errors, 'data_contract.order_column')} hint="Usually when the row arrived. It decides which repeat is kept.">
            {(p) => <ColumnSelect {...p} columns={columns} types={types} value={form.order} none="File order" first={dates} onChange={(order) => set({ order })} />}
          </Field>
        </div>
        {dates.length > 0 && (
          <fieldset className="stack">
            <legend className="legend">Day and month order</legend>
            <p className="hint">A date such as 04/12/2025 can mean two days. If you do not say which comes first, those values are flagged and left empty, never guessed.</p>
            <ul className="date-orders">
              {dates.map((c) => (
                <li key={c}><span className="wrap">{c}</span>
                  <Segmented name={`order-${c}`} legend={`Day and month order of ${c}`} hideLegend value={form.dateOrder[c] ?? 'none'}
                    options={[{ value: 'none', label: 'Not sure' }, { value: 'day_first', label: 'Day first' }, { value: 'month_first', label: 'Month first' }]}
                    onChange={(value: DateOrder | 'none') => {
                      const others = Object.entries(form.dateOrder).filter(([column]) => column !== c)
                      set({ dateOrder: Object.fromEntries(value === 'none' ? others : [...others, [c, value]]) })
                    }} /></li>
              ))}
            </ul>
            {errorAt(errors, 'data_contract.date_order') && <p className="field-error">{errorAt(errors, 'data_contract.date_order')}</p>}
          </fieldset>
        )}
        {numbers.length > 0 && (
          <details>
            <summary>Units for numbers (optional)</summary>
            <div className="grid-2">
              {numbers.map((c) => <Field key={c} label={<span className="wrap">{c}</span>}>{(p) => <input {...p} maxLength={40} placeholder="Such as USD, days or kg" value={form.units[c] ?? ''} onChange={(e) => set({ units: { ...form.units, [c]: e.target.value } })} />}</Field>)}
            </div>
          </details>
        )}
      </Step>

      <Step number={3} title="Choose the goal">
        <Segmented name="goal" legend="What do you need?" hideLegend value={form.goal} onChange={(goal) => set({ goal })}
          options={[{ value: 'describe', label: 'Describe the data' }, { value: 'predict', label: 'Describe it and predict an outcome' }]} />
        {needsGoal.map((d) => <Note key={d.code} tone="attention" icon="alert">{d.message}</Note>)}
        {form.goal === 'describe' && <p className="hint">You get cleaned data, a quality report and charts. No model is trained.</p>}
        {form.goal === 'predict' && !session.policy.allow_training && <Note tone="attention" icon="lock">Your organization’s policy does not allow training models, so the run will stop at the description.</Note>}
        {form.goal === 'predict' && <ObjectiveForm objective={form.objective} columns={columns} types={types} errors={errors} onChange={(objective) => set({ objective })} />}
      </Step>

      <Step number={4} title="Choose who plans the stages">
        <Field label="Plan" hint={form.workflow ? 'The stages run exactly as published.' : 'Luna reads the data profile, picks the stages and gives a reason for each one.'}>
          {(p) => (
            <select {...p} value={form.workflow} onChange={(e) => set({ workflow: e.target.value })}>
              <option value="">Planned by Luna</option>
              {form.workflow && !revision && <option value={form.workflow}>Workflow used by the earlier run</option>}
              {templates.filter((t) => t.revisions.length > 0).map((t) => (
                <optgroup key={t.id} label={t.name}>{t.revisions.toSorted((a, b) => b.number - a.number).map((r) => <option key={r.id} value={r.id}>{t.name}, revision {r.number}</option>)}</optgroup>
              ))}
            </select>
          )}
        </Field>
        {!form.workflow && <SkillPicker chosen={form.skills} onChange={(skills) => set({ skills })} />}
        {inPlan.length > 0 && (
          <Note tone="attention" icon="alert">
            <strong>This workflow cannot run on this file yet.</strong>
            <ul>{inPlan.map((d, i) => <li key={i}>{d.message}</li>)}</ul>
            {revision && <Link to={`/workflows/${revision.template.id}`}>Open the workflow</Link>}
          </Note>
        )}
        <details open={['max_seconds', 'max_memory_mb', 'max_trials'].some((f) => errors[`budget.${f}`]) || undefined}>
          <summary>Limits: {form.limits.minutes} minutes, {form.limits.memory} MB, {plural(Number(form.limits.trials) || 0, 'model trial')}</summary>
          <div className="grid-2">
            <Field label="Time, in minutes" error={errors['budget.max_seconds']}>{(p) => <input {...p} inputMode="decimal" value={form.limits.minutes} onChange={(e) => set({ limits: { ...form.limits, minutes: e.target.value } })} />}</Field>
            <Field label="Memory per stage, in MB" error={errors['budget.max_memory_mb']}>{(p) => <input {...p} inputMode="numeric" value={form.limits.memory} onChange={(e) => set({ limits: { ...form.limits, memory: e.target.value } })} />}</Field>
            <Field label="Model trials" error={errors['budget.max_trials']}>{(p) => <input {...p} inputMode="numeric" value={form.limits.trials} onChange={(e) => set({ limits: { ...form.limits, trials: e.target.value } })} />}</Field>
          </div>
        </details>
      </Step>
    </>}

    <footer className="setup-end">
      {start.isError && !placed && <ErrorNote title="The run did not start." error={start.error} />}
      {(placed || (checked && missing.length > 0)) && <p className="field-error" role="alert">Some answers above need another look before the run can start.</p>}
      <div className="actions">
        <button type="button" className="btn primary" disabled={start.isPending} onClick={submit}>{start.isPending ? 'Starting' : 'Start the run'}</button>
        <Link className="btn quiet" to={`/projects/${projectId}`}>Cancel</Link>
      </div>
    </footer>
  </>
}
