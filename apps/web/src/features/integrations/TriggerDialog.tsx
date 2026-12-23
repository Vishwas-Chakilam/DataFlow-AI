import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import type { DatasetVersion, Schedule, Trigger } from '../../api/types'
import { useSession } from '../../app/session'
import { when } from '../../components/format'
import { Dialog, ErrorNote, Field, Note, Segmented } from '../../components/ui'
import { canBuild } from '../../components/words'
import { checkMinutes, myTimeZone, timeZones, WEEKDAYS } from './logic'

type Minutes = 15 | 30 | 60
interface When { schedule: Schedule; minutes: Minutes }

const startWith = (t?: Trigger): When => ({
  schedule: t?.kind === 'schedule' && t.schedule ? t.schedule : { every: 'day', hour: 7, minute: 0, weekday: 1, cron: null, time_zone: myTimeZone() },
  minutes: checkMinutes(t?.schedule ?? null),
})

/** When it runs. Shared by setting up and changing. */
function WhenFields({ kind, fromSource, value, onChange, errors }: { kind: Trigger['kind']; fromSource: boolean; value: When; onChange: (value: When) => void; errors: Record<string, string> }) {
  const s = value.schedule
  const set = (change: Partial<Schedule>) => onChange({ ...value, schedule: { ...s, ...change } })
  if (kind === 'api') return null
  if (kind === 'arrival') {
    if (!fromSource) return <p className="hint">It starts as soon as someone uploads a new version and the file is ready.</p>
    return (
      <Field label="Look for new data every">
        {(props) => <select {...props} value={value.minutes} onChange={(e) => onChange({ ...value, minutes: Number(e.target.value) as Minutes })}><option value={15}>15 minutes</option><option value={30}>30 minutes</option><option value={60}>Hour</option></select>}
      </Field>
    )
  }
  const clock = `${String(s.hour ?? 0).padStart(2, '0')}:${String(s.minute ?? 0).padStart(2, '0')}`
  const zones = timeZones()
  return <>
    <Segmented name="every" legend="How often" value={s.every} options={[{ value: 'hour', label: 'Hour' }, { value: 'day', label: 'Day' }, { value: 'week', label: 'Week' }, { value: 'cron', label: 'Own rule' }]}
      onChange={(every) => set({ every, cron: every === 'cron' ? s.cron ?? '0 7 1 * *' : null })} />
    {s.every === 'week' && (
      <Field label="On">
        {(props) => <select {...props} value={s.weekday} onChange={(e) => set({ weekday: Number(e.target.value) })}>{WEEKDAYS.map((d) => <option key={d.value} value={d.value}>{d.label}</option>)}</select>}
      </Field>
    )}
    {(s.every === 'day' || s.every === 'week') && (
      <Field label="At">
        {(props) => <input {...props} type="time" required value={clock} onChange={(e) => { const [hour, minute] = e.target.value.split(':').map(Number); if (hour !== undefined && minute !== undefined) set({ hour, minute }) }} />}
      </Field>
    )}
    {s.every === 'hour' && (
      <Field label="Minutes past the hour" error={errors['schedule.minute']}>
        {(props) => <input {...props} type="number" min={0} max={59} required value={s.minute} onChange={(e) => set({ minute: Number(e.target.value) })} />}
      </Field>
    )}
    {s.every === 'cron' && (
      <Field label="Rule" hint="A cron expression: minute, hour, day of the month, month and day of the week. 0 7 1 * * means 07:00 on the first of each month." error={errors['schedule.cron']}>
        {(props) => <input {...props} maxLength={100} required spellCheck={false} value={s.cron ?? ''} onChange={(e) => set({ cron: e.target.value })} />}
      </Field>
    )}
    {s.every !== 'hour' && (
      <Field label="Time zone" hint="It follows daylight saving time." error={errors['schedule.time_zone']}>
        {(props) => (
          <select {...props} value={s.time_zone} onChange={(e) => set({ time_zone: e.target.value })}>
            {!zones.includes(s.time_zone ?? 'UTC') && <option value={s.time_zone}>{s.time_zone}</option>}
            {zones.map((z) => <option key={z} value={z}>{z.replaceAll('_', ' ')}</option>)}
          </select>
        )}
      </Field>
    )}
    {errors.schedule && <Note tone="attention" icon="alert">{errors.schedule}</Note>}
  </>
}

const timing = (kind: Trigger['kind'], fromSource: boolean, value: When) => ({
  schedule: kind === 'schedule' ? value.schedule : null, check_minutes: kind === 'arrival' && fromSource ? value.minutes : null,
})

export function EditTriggerDialog({ trigger, onClose }: { trigger: Trigger; onClose: () => void }) {
  const client = useQueryClient()
  const [name, setName] = useState(trigger.name)
  const [value, setValue] = useState(() => startWith(trigger))
  const save = useMutation({
    mutationFn: () => call(api.PUT('/api/v1/triggers/{trigger_id}', {
      params: { path: { trigger_id: trigger.id } }, body: { expected_revision: trigger.revision, name: name.trim(), ...timing(trigger.kind, trigger.source_id !== null, value) },
    })),
    onSuccess: async () => { onClose(); await client.invalidateQueries({ queryKey: ['triggers'] }) },
  })
  const errors = fieldErrors(save.error)
  return (
    <Dialog sheet title={`Change ${trigger.name}`} onClose={onClose}>
      <form className="in-form" onSubmit={(e) => { e.preventDefault(); if (name.trim() && !save.isPending) save.mutate() }}>
        <Field label="Name" error={errors.name}>{(props) => <input {...props} maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />}</Field>
        <WhenFields kind={trigger.kind} fromSource={trigger.source_id !== null} value={value} onChange={setValue} errors={errors} />
        <p className="hint">To use other data or another setup, make a new automatic run.</p>
        {save.isError && Object.keys(errors).length === 0 && <ErrorNote error={save.error} />}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!name.trim() || save.isPending}>Save changes</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}

/** Data, what to do with it, and when. `onToken` gets the token of a new entry that other systems call. */
export function NewTriggerDialog({ projectId, versions, onToken, onClose }: {
  projectId: string; versions: DatasetVersion[]; onToken: (made: { trigger: Trigger; token: string }) => void; onClose: () => void
}) {
  const client = useQueryClient()
  const { role } = useSession()
  const sources = useQuery(queries.sources(projectId))
  const runs = useQuery(queries.runs({ project_id: projectId, status: ['completed', 'completed_partial'], limit: 50 }))
  const templates = useQuery(queries.templates())
  const datasets = [...new Map(versions.map((v) => [v.dataset_id, v.dataset_name])).entries()]
  const [kind, setKind] = useState<Trigger['kind']>('schedule')
  const [data, setData] = useState('')
  const [work, setWork] = useState<string | null>(null)
  const [name, setName] = useState<string | null>(null)
  const [value, setValue] = useState(() => startWith())

  const chosen = data || (sources.data?.[0] ? `source:${sources.data[0].id}` : datasets[0] ? `dataset:${datasets[0][0]}` : '')
  const [from, dataId = ''] = chosen.split(':')
  const fromSource = from === 'source'
  const dataName = fromSource ? sources.data?.find((s) => s.id === dataId)?.name : datasets.find(([id]) => id === dataId)?.[1]
  // Runs of the same data come first: their setup is the one most likely to fit.
  const same = runs.data?.filter((r) => r.dataset_name === dataName) ?? []
  const other = runs.data?.filter((r) => r.dataset_name !== dataName) ?? []
  const published = templates.data?.flatMap((t) => { const last = t.revisions.toSorted((a, b) => b.number - a.number)[0]; return last ? [{ id: last.id, word: `${t.name}, revision ${last.number}` }] : [] }) ?? []
  const wanted = work ?? (same[0] ? `run:${same[0].id}` : fromSource ? 'import:' : '')
  const doing = !fromSource && wanted === 'import:' ? '' : wanted
  const [step, stepId = ''] = doing.split(':')
  const shownName = name ?? (dataName ? `${dataName}${kind === 'schedule' ? ' on schedule' : kind === 'arrival' ? ' when new data arrives' : ' on request'}` : '')

  const create = useMutation({
    mutationFn: () => call(api.POST('/api/v1/projects/{project_id}/triggers', {
      params: { path: { project_id: projectId } },
      body: {
        name: shownName.trim(), kind, ...(fromSource ? { source_id: dataId } : { dataset_id: dataId }),
        ...(step === 'run' && { setup_run_id: stepId }), ...(step === 'plan' && { plan_revision_id: stepId }), ...timing(kind, fromSource, value),
      },
    })),
    onSuccess: async ({ trigger, token }) => {
      onClose()
      if (token) onToken({ trigger, token })
      await client.invalidateQueries({ queryKey: ['triggers'] })
    },
  })
  const errors = fieldErrors(create.error)
  const runOption = (r: (typeof same)[number]) => <option key={r.id} value={`run:${r.id}`}>{r.dataset_name}, version {r.dataset_version}, {when(r.created_at)}{r.has_prediction_contract ? ', with a prediction' : ''}</option>
  const ready = Boolean(shownName.trim() && dataId && doing)

  return (
    <Dialog sheet title="New automatic run" onClose={onClose}>
      <form className="in-form" onSubmit={(e) => { e.preventDefault(); if (ready && !create.isPending) create.mutate() }}>
        <Field label="Data">
          {(props) => (
            <select {...props} value={chosen} onChange={(e) => { setData(e.target.value); setWork(null) }}>
              {!chosen && <option value="">Nothing to choose yet</option>}
              {sources.data && sources.data.length > 0 && <optgroup label="Import first">{sources.data.map((s) => <option key={s.id} value={`source:${s.id}`}>{s.name} from {s.connection_name}</option>)}</optgroup>}
              {datasets.length > 0 && <optgroup label="Newest version of a file">{datasets.map(([id, label]) => <option key={id} value={`dataset:${id}`}>{label}</option>)}</optgroup>}
            </select>
          )}
        </Field>
        <Field label="What to do" hint={step === 'run' ? 'The same setup runs again, and the results are compared with the time before.' : step === 'import' ? 'Each time adds a new version of the file.' : undefined}>
          {(props) => (
            <select {...props} value={doing} onChange={(e) => setWork(e.target.value)}>
              {!doing && <option value="">Choose a setup</option>}
              {fromSource && <option value="import:">Only import the data</option>}
              {same.length > 0 && <optgroup label={`Repeat a run of ${dataName}`}>{same.map(runOption)}</optgroup>}
              {other.length > 0 && <optgroup label="Repeat a run of other data">{other.map(runOption)}</optgroup>}
              {published.length > 0 && <optgroup label="Published workflow">{published.map((p) => <option key={p.id} value={`plan:${p.id}`}>{p.word}</option>)}</optgroup>}
            </select>
          )}
        </Field>
        {chosen && !doing && same.length + other.length + published.length === 0 && <Note>Finish one run in this project first. Its setup can then repeat by itself.</Note>}
        <Segmented name="kind" legend="Start it" value={kind} onChange={setKind}
          options={[{ value: 'schedule', label: 'On a schedule' }, { value: 'arrival', label: 'When data arrives' }, ...(canBuild(role) ? [{ value: 'api' as const, label: 'From another system' }] : [])]} />
        {kind === 'api' && <p className="hint">You get a token that the other system sends with its call. It is shown once.</p>}
        <WhenFields kind={kind} fromSource={fromSource} value={value} onChange={setValue} errors={errors} />
        <Field label="Name" error={errors.name}>{(props) => <input {...props} maxLength={120} value={shownName} onChange={(e) => setName(e.target.value)} />}</Field>
        <p className="hint">It runs with your permissions, skips a turn if the last run is still going, and pauses after three failures in a row.</p>
        {create.isError && Object.keys(errors).length === 0 && <ErrorNote error={create.error} />}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!ready || create.isPending}>Set it up</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}
