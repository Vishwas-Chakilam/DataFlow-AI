import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { api, call, newId } from '../../api/client'
import { queries } from '../../api/queries'
import type { Algorithm, ModelIdea, TrainingRequest } from '../../api/types'
import { useCurrentProject, useSession } from '../../app/session'
import { ago, count, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Empty, ErrorNote, Field, Load, Note, PageHead, Segmented, Skeleton, Status } from '../../components/ui'
import { canEdit, RUN_STATUS } from '../../components/words'
import { More, Section } from '../results/parts'
import { firstPick, GOAL, offeredFor, READINESS } from './logic'
import './models.css'

export function ModelsPage() {
  const project = useCurrentProject()
  const { role } = useSession()
  const [params, setParams] = useSearchParams()
  const datasets = useQuery({ ...queries.datasets(project?.id ?? ''), enabled: Boolean(project) })
  const ready = datasets.data?.filter((d) => d.status === 'ready') ?? []
  // A link may name a dataset from another project, so it is read by itself.
  const asked = params.get('dataset')
  const linked = useQuery({ ...queries.dataset(asked ?? ''), enabled: Boolean(asked) })
  const chosen = asked ? ready.find((d) => d.id === asked) ?? (linked.data?.status === 'ready' ? linked.data : undefined) : ready[0]
  const listed = chosen && !ready.some((d) => d.id === chosen.id) ? [chosen, ...ready] : ready
  return (
    <div className="page">
      <title>Models · DataFlowAI</title>
      <PageHead title="Models" lead="See what your data can predict, train one or several models, and download the ones that work." />
      {!project ? <Skeleton rows={3} /> : (
        <Load query={datasets} rows={3}>
          {() => !chosen ? (
            linked.isFetching ? <Skeleton rows={3} /> : (
              <Empty icon="data" title={asked ? 'This data is not available' : 'No data to learn from yet'} action={<Link className="btn primary" to={`/projects/${project.id}`}>Go to your data</Link>}>
                {asked ? 'It may have been deleted.' : 'Models learn from a table of past records. Add one first.'}
              </Empty>
            )
          ) : (
            <>
              <div className="model-source">
                <Field label="Data to learn from">{(p) => (
                  <select {...p} value={chosen.id} onChange={(e) => setParams({ dataset: e.target.value }, { replace: true })}>
                    {listed.map((d) => <option key={d.id} value={d.id}>{d.dataset_name}, version {d.number}</option>)}
                  </select>
                )}</Field>
              </div>
              <Ideas key={chosen.id} versionId={chosen.id} edit={canEdit(role)} />
              <Trained projectId={project.id} />
            </>
          )}
        </Load>
      )}
    </div>
  )
}

function Ideas({ versionId, edit }: { versionId: string; edit: boolean }) {
  const client = useQueryClient()
  const state = useQuery(queries.modelIdeas(versionId))
  const [picked, setPicked] = useState<string | null>(null)
  const find = useMutation({
    mutationFn: () => call(api.POST('/api/v1/dataset-versions/{version_id}/model-ideas', { params: { path: { version_id: versionId } } })),
    onSuccess: (now) => client.setQueryData(queries.modelIdeas(versionId).queryKey, now),
  })
  return (
    <Load query={state} rows={4}>
      {(now) => {
        const start = edit && <button type="button" className="btn primary" disabled={find.isPending} onClick={() => find.mutate()}>{now.status === 'failed' ? 'Try again' : 'See what it can predict'}</button>
        if (now.status === 'working') return <Note tone="active" icon="ring"><span role="status">Reading every column to see which models this data supports. You can leave this page and come back.</span></Note>
        if (now.status !== 'done' || !now.ideas) {
          return <>
            <Empty icon={now.status === 'failed' ? 'alert' : 'train'} title={now.status === 'failed' ? 'The possible models could not be worked out' : 'What can this data predict?'} action={start}>
              {now.message ?? (edit ? 'Every column is measured to find goals that the data really supports.' : 'Nobody has checked this data for possible models yet. An analyst can start that.')}
            </Empty>
            {find.isError && <ErrorNote error={find.error} />}
          </>
        }
        const { ideas, nothing_fits: nothing, row_count: rows } = now.ideas
        return (
          <Section title="What this data can support" hint={`Worked out from all ${count(rows)} rows with fixed rules. Nothing was sent to a language model.`}>
            {nothing && <Note tone="attention" icon="info">{nothing}</Note>}
            <ul className="ideas">
              {ideas.map((idea) => <Idea key={idea.id} idea={idea} versionId={versionId} edit={edit} open={picked === idea.id} onToggle={() => setPicked(picked === idea.id ? null : idea.id)} />)}
            </ul>
          </Section>
        )
      }}
    </Load>
  )
}

function Idea({ idea, versionId, edit, open, onToggle }: { idea: ModelIdea; versionId: string; edit: boolean; open: boolean; onToggle: () => void }) {
  const out = idea.fields_left_out ?? []
  return (
    <li className={`idea${open ? ' open' : ''}`}>
      <div className="idea-main">
        <div className="grow">
          <p className="hint">{GOAL[idea.task]}</p>
          <h3 className="wrap">{idea.title}</h3>
          <Status label={READINESS[idea.readiness]} small />
        </div>
        {edit && idea.readiness !== 'not_ready' && <button type="button" className={open ? 'btn' : 'btn primary'} aria-expanded={open} onClick={onToggle}>{open ? 'Close' : 'Choose models'}<span className="sr-only"> for {idea.title}</span></button>}
      </div>
      <ul className="plain-list">
        {idea.why.map((w) => <li key={w}>{w}</li>)}
        {idea.concerns?.map((c) => <li key={c} className="concern"><Icon name="alert" size={15} /><span>{c}</span></li>)}
      </ul>
      {out.length > 0 && (
        <More title={`${plural(out.length, 'column')} left out, and why`}>
          <ul className="rows">{out.map((d) => <li key={d.subject}><div className="grow"><p className="title">{d.subject}</p><p className="sub">{d.reason}</p></div></li>)}</ul>
        </More>
      )}
      {open && <Choose idea={idea} versionId={versionId} />}
    </li>
  )
}

const MISTAKE = [{ value: 'same', label: 'Both are equally bad' }, { value: 'missed', label: 'Missing a real one' }, { value: 'false_alarm', label: 'A false alarm' }] as const

function Choose({ idea, versionId }: { idea: ModelIdea; versionId: string }) {
  const algorithms = useQuery(queries.algorithms())
  const navigate = useNavigate()
  const client = useQueryClient()
  const [key] = useState(newId)
  const [chosen, setChosen] = useState(() => firstPick(idea))
  const [lookFor, setLookFor] = useState(idea.contract.positive_label ?? null)
  const [mistake, setMistake] = useState<(typeof MISTAKE)[number]['value']>('same')
  const [ahead, setAhead] = useState(String(idea.contract.periods_ahead ?? ''))
  const [skipped, setSkipped] = useState<string[]>([])
  const train = useMutation({
    mutationFn: (body: TrainingRequest) => call(api.POST('/api/v1/model-runs', { body })),
    onSuccess: (run) => {
      void client.invalidateQueries({ queryKey: ['runs'] })
      void navigate(`/runs/${run.id}/model`)
    },
  })
  const fields = idea.task === 'forecast' ? [] : idea.fields_used ?? []
  const periods = Number(ahead)
  const wrongPeriods = idea.task === 'forecast' && !(Number.isInteger(periods) && periods >= 1 && periods <= 366)
  const toggle = (list: string[], name: string) => (list.includes(name) ? list.filter((n) => n !== name) : [...list, name])
  const submit = () => train.mutate({
    dataset_version_id: versionId, idea_id: idea.id, algorithms: chosen as TrainingRequest['algorithms'], leave_out: skipped, request_key: key,
    worse_mistake: idea.task === 'binary' ? mistake : 'same', look_for: idea.task === 'binary' ? lookFor : null, periods_ahead: idea.task === 'forecast' ? periods : null,
  })
  return (
    <form className="choose" onSubmit={(e) => { e.preventDefault(); submit() }}>
      <Load query={algorithms} rows={3}>{(all) => {
        const offered = offeredFor(idea, all)
        const suitable = offered.filter((a) => idea.algorithms?.includes(a.key))
        return (
          <fieldset>
            <legend className="legend">Which models should compete?</legend>
            <p className="hint">Pick one or several. All are tested the same way, and one that fails does not stop the others.</p>
            <div className="algorithms">
              {offered.map((a) => <Option key={a.key} algorithm={a} suitable={suitable.includes(a)} checked={chosen.includes(a.key)} onChange={() => setChosen(toggle(chosen, a.key))} technical={a.technical_names[idea.task]!} />)}
            </div>
            {suitable.length > chosen.length && <button type="button" className="link" onClick={() => setChosen(suitable.map((a) => a.key))}>Choose all {suitable.length}</button>}
          </fieldset>
        )
      }}</Load>
      {idea.task === 'binary' && (idea.answers?.length ?? 0) === 2 && (
        <>
          <Segmented name={`look-${idea.id}`} legend="Which answer are you looking for?" value={lookFor} onChange={setLookFor} options={idea.answers!.map((a) => ({ value: a, label: a }))} />
          <div className="stack">
            <Segmented name={`mistake-${idea.id}`} legend="Which mistake is worse for you?" value={mistake} onChange={setMistake} options={[...MISTAKE]} />
            {mistake !== 'same' && <p className="hint">It counts three times as much as the other one when the models are tuned.</p>}
          </div>
        </>
      )}
      {idea.task === 'forecast' && (
        <Field label={`How many ${idea.contract.period}s ahead?`} hint="Looking further ahead needs more history and is less certain." error={wrongPeriods ? 'Enter a whole number from 1 to 366.' : undefined}>
          {(p) => <input {...p} className="short" type="number" min={1} max={366} value={ahead} onChange={(e) => setAhead(e.target.value)} />}
        </Field>
      )}
      {fields.length > 1 && (
        <More title={`Columns the models may use (${fields.length - skipped.length} of ${fields.length})`}>
          <p className="hint">Untick anything you would not know yet at the moment you need the answer.</p>
          <div className="field-list">{fields.map((f) => <label key={f} className="check-row"><input type="checkbox" checked={!skipped.includes(f)} onChange={() => setSkipped(toggle(skipped, f))} /><span className="wrap">{f}</span></label>)}</div>
        </More>
      )}
      {train.isError && <ErrorNote title="Training did not start." error={train.error} />}
      <div className="actions">
        <button type="submit" className="btn primary" disabled={train.isPending || chosen.length === 0 || wrongPeriods || (fields.length > 0 && skipped.length === fields.length)}>
          <Icon name="train" size={16} />{chosen.length > 1 ? `Train ${chosen.length} models` : 'Train this model'}
        </button>
        <span className="hint">{chosen.length === 0 ? 'Choose at least one model.' : 'The data is cleaned first. Nothing in your original file changes.'}</span>
      </div>
    </form>
  )
}

function Option({ algorithm: a, technical, suitable, checked, onChange }: { algorithm: Algorithm; technical: string; suitable: boolean; checked: boolean; onChange: () => void }) {
  return (
    <label className={`algorithm${suitable ? '' : ' off'}`}>
      <input type="checkbox" checked={checked} disabled={!suitable} onChange={onChange} />
      <span>
        <strong>{a.name}</strong>{a.deep_learning && <span className="badge">Deep learning</span>}
        <span className="block">{a.good_for}</span>
        <span className="hint block">{suitable ? a.limits : 'Not offered here: it needs more records, or fewer columns, than this data has.'}</span>
        <span className="hint block">{technical}</span>
      </span>
    </label>
  )
}

function Trained({ projectId }: { projectId: string }) {
  const runs = useQuery(queries.runs({ project_id: projectId, mode: 'models', limit: 20 }))
  if (!runs.data?.length) return null
  return (
    <Section title="Trained before">
      <ul className="rows">
        {runs.data.map((r) => (
          <li key={r.id}>
            <div className="grow">
              <Link className="title" to={`/runs/${r.id}/model`}>{r.title ?? 'Models'}</Link>
              <p className="sub">{r.dataset_name}, version {r.dataset_version}. {r.created_by}, {ago(r.created_at)}</p>
            </div>
            <Status label={RUN_STATUS[r.status]} small />
          </li>
        ))}
      </ul>
    </Section>
  )
}
