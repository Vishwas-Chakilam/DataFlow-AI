import { useQuery } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router'
import { queries } from '../../api/queries'
import type { SystemView } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, bytes, calendarDay, count, duration, percent, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Empty, Load, Note, PageHead, Proportion, Segmented, Status } from '../../components/ui'
import { Table } from '../../components/Table'
import { canOperate } from '../../components/words'
import { Section } from '../results/parts'
import { workWord } from '../run/timeline'
import { Alerts } from './Alerts'
import { Failures } from './Failures'
import './operations.css'
import { modelError, partJob, partWord, purposeWord, queueWord, reasonWord, STATE, tokens, verdict, WHY_NO_TEMPORAL } from './system'

export function SystemPage() {
  const { role } = useSession()
  return (
    <div className="page">
      <title>System · DataFlowAI</title>
      {canOperate(role) ? <System /> : <Empty icon="lock" title="Your role cannot see this page">It shows how the service is running, not your data. Developers and admins can open it.</Empty>}
    </div>
  )
}

function System() {
  const system = useQuery(queries.system())
  const [params] = useSearchParams()
  return (
    <>
      <PageHead title="System" lead="Whether every part of DataFlowAI is working, and how your organization’s work is moving. Updates every few seconds.">
        {system.data?.temporal_url && <a className="btn" href={system.data.temporal_url} target="_blank" rel="noreferrer">Open Temporal<Icon name="right" size={15} /></a>}
      </PageHead>
      <Load query={system} rows={10}>
        {(s) => {
          const now = verdict(s)
          return (
            <>
              <div className="ops-notes">
                {params.get('temporal') === 'refused' && s.temporal !== 'open' && <Note icon="lock">Temporal’s dashboard did not open. {WHY_NO_TEMPORAL[s.temporal]}</Note>}
                {system.isError
                  ? <Note tone="attention" icon="alert">These figures are not updating because the server cannot be reached.</Note>
                  : <Note tone={now.tone} icon={now.tone === 'good' ? 'done' : 'alert'}>{now.text}</Note>}
              </div>
              <Alerts />
              <Parts view={s} />
              <Queues view={s} />
              <div className="ops-grid"><Work view={s} /><Space view={s} /></div>
              <History />
              <Workers view={s} />
              <Temporal view={s} />
            </>
          )
        }}
      </Load>
    </>
  )
}

const Fact = ({ term, note, children }: { term: string; note?: ReactNode; children: ReactNode }) => (
  <div><dt>{term}{note && <span className="hint">{note}</span>}</dt><dd>{children}</dd></div>
)
const Unread = () => <span className="muted">Could not be read</span>

const Parts = ({ view }: { view: SystemView }) => (
  <Section title="Parts">
    <Table caption="The parts of this installation" rows={view.components} rowKey={(c) => c.component} empty="Nothing has been measured yet." columns={[
      { key: 'name', label: 'Part', render: (c) => <>{partWord(c.component)}<span className="hint ops-job">{partJob(c.component)}</span></> },
      { key: 'state', label: 'State', render: (c) => <><Status small label={STATE[c.state]} />{c.state === 'down' && <span className="hint ops-job">{reasonWord(c.reason)}</span>}</> },
      { key: 'since', label: 'Since', render: (c) => <span className="ops-when">{ago(c.since, Date.parse(view.server_time))}</span> },
      { key: 'answer', label: 'Answers in', numeric: true, render: (c) => (c.response_seconds === null ? '–' : c.response_seconds < 1 ? `${Math.max(1, Math.round(c.response_seconds * 1000))} ms` : duration(c.response_seconds)) },
      { key: 'share', label: 'Answered in the last 24 h', numeric: true, render: (c) => (c.answered_share === null ? '–' : percent(c.answered_share)) },
      { key: 'version', label: 'Version', render: (c) => c.version ?? '–' },
    ]} />
  </Section>
)

const Queues = ({ view }: { view: SystemView }) => (
  <Section title="Work in line" hint="Each kind of work has its own line. Waiting work is for the whole installation; running work is your organization’s.">
    <Table caption="Work in line" rows={view.queues} rowKey={(q) => q.queue} empty="Nothing has been measured yet." columns={[
      { key: 'kind', label: 'Kind of work', render: (q) => queueWord(q.queue) },
      { key: 'state', label: 'Workers', render: (q) => <Status small label={q.state === 'ok' ? { ...STATE.ok, word: q.workers === null ? 'Ready' : `${count(q.workers)} ready` } : { ...STATE[q.state], word: q.state === 'off' ? 'Turned off' : 'No worker' }} /> },
      { key: 'poll', label: 'Last heard from', render: (q) => (q.last_poll ? ago(q.last_poll, Date.parse(view.server_time)) : <Unread />) },
      { key: 'waiting', label: 'Waiting', numeric: true, render: (q) => (q.waiting === null ? <Unread /> : count(q.waiting)) },
      { key: 'oldest', label: 'Oldest has waited', numeric: true, render: (q) => (q.waiting && q.oldest_seconds !== null ? duration(q.oldest_seconds) : '–') },
      { key: 'running', label: 'Running', numeric: true, render: (q) => (q.running === null ? '–' : count(q.running)) },
    ]} />
  </Section>
)

const Work = ({ view: { work } }: { view: SystemView }) => (
  <Section title="Right now">
    <dl className="ops-facts">
      <Fact term="Runs in progress" note={`${plural(work.stages_running, 'stage')} running`}>{count(work.runs_working)}</Fact>
      <Fact term="Runs waiting for a person" note="Paused, or waiting for a review">{count(work.runs_waiting_for_people)}</Fact>
      <Fact term="Files being checked">{count(work.files_checking)}</Fact>
      <Fact term="Imports in progress" note="From connected data stores">{count(work.imports_working)}</Fact>
      <Fact term="Messages to hand over" note={work.oldest_delivery_seconds === null ? 'Nothing is held up' : `The oldest has waited ${duration(work.oldest_delivery_seconds)}`}>{count(work.deliveries_waiting)}</Fact>
      <Fact term="Time to hand over" note="In the last 24 hours, 19 of 20 were handed over within this time">{work.delivery_seconds_p95 === null ? 'None sent' : duration(work.delivery_seconds_p95)}</Fact>
    </dl>
  </Section>
)

function Space({ view }: { view: SystemView }) {
  const { disk, database } = view
  return (
    <Section title="Space and updates">
      <dl className="ops-facts">
        <Fact term="Disk for files" note={disk ? <><Proportion label={`${percent(disk.disk_total - disk.disk_free, disk.disk_total)} used`} total={disk.disk_total} parts={[{ label: 'Used', value: disk.disk_total - disk.disk_free, tone: 'kept' }]} />{percent(disk.disk_free, disk.disk_total)} free of {bytes(disk.disk_total)}</> : undefined}>{disk ? `${bytes(disk.disk_free)} free` : <Unread />}</Fact>
        <Fact term="Your organization’s files" note={`Allowance ${bytes(view.quota_bytes)}`}>{bytes(view.stored_bytes)}</Fact>
        <Fact term="Database" note={database ? `${count(database.connections)} of ${count(database.connections_allowed)} connections in use` : undefined}>{database ? bytes(database.bytes) : <Unread />}</Fact>
        <Fact term="Virus signatures" note={view.signatures_at ? 'When the scanner’s newest signatures were published' : undefined}>
          {view.signatures_at ? calendarDay(view.signatures_at) : view.components.find((c) => c.component === 'scanner')?.state === 'off' ? <span className="muted">Scanner turned off</span> : <Unread />}
        </Fact>
      </dl>
    </Section>
  )
}

const PERIODS = [{ value: '1', label: '24 hours' }, { value: '7', label: '7 days' }, { value: '30', label: '30 days' }]

function History() {
  const [days, setDays] = useState('7')
  const activity = useQuery(queries.systemActivity(Number(days)))
  const registry = useQuery(queries.registry())
  const stepWord = (kind: string) => registry.data?.nodes.find((n) => n.kind === kind)?.title ?? workWord(kind)
  return (
    <Section title="History" aside={<Segmented name="period" legend="Period" hideLegend value={days} options={PERIODS} onChange={setDays} />}
      hint={activity.data && <>{plural(activity.data.runs.finished, 'run')} ended, {count(activity.data.runs.failed)} of them failed.{activity.data.runs.median_seconds !== null && ` A run usually takes ${duration(activity.data.runs.median_seconds)}.`}</>}>
      <Load query={activity} rows={6}>
        {(a) => (
          <div className={activity.isPlaceholderData ? 'ops-history is-old' : 'ops-history'}>
            <Failures view={a} />
            <div>
              <h3>How long steps take</h3>
              <Table caption="How long steps take" rows={a.durations} rowKey={(d) => d.kind} empty="No step finished in this period." initialSort={{ key: 'usual', descending: true }} columns={[
                { key: 'step', label: 'Step', sort: (d) => stepWord(d.kind), render: (d) => stepWord(d.kind) },
                { key: 'count', label: 'Finished', numeric: true, sort: (d) => d.count, render: (d) => count(d.count) },
                { key: 'usual', label: 'Usually', numeric: true, sort: (d) => d.median_seconds, render: (d) => duration(d.median_seconds) },
                { key: 'slow', label: 'Slowest 1 in 20', numeric: true, sort: (d) => d.p95_seconds, render: (d) => `over ${duration(d.p95_seconds)}` },
                { key: 'wait', label: 'Longest usual wait for a worker', numeric: true, sort: (d) => d.p95_wait_seconds ?? -1, render: (d) => (d.p95_wait_seconds === null ? <Unread /> : duration(d.p95_wait_seconds)) },
              ]} />
            </div>
            <div>
              <h3>Planning with a language model</h3>
              {!a.planner_model && !a.models.length ? <p className="muted">No language model is used for planning. Luna plans with its built-in rules.</p> : (
                <Table caption="Requests to plan runs" rows={a.models} rowKey={(m) => `${m.model} ${m.purpose}`} empty={`${a.planner_model ?? 'The model'} planned nothing in this period.`} columns={[
                  { key: 'model', label: 'Model', render: (m) => <span className="wrap">{m.model}<span className="hint ops-job">{purposeWord(m.purpose)}</span></span> },
                  { key: 'calls', label: 'Requests', numeric: true, sort: (m) => m.calls, render: (m) => count(m.calls) },
                  { key: 'failed', label: 'Failed', numeric: true, sort: (m) => m.failed, render: (m) => count(m.failed) },
                  { key: 'usual', label: 'Usually answers in', numeric: true, sort: (m) => m.median_seconds, render: (m) => duration(m.median_seconds) },
                  { key: 'slow', label: 'Slowest 1 in 20', numeric: true, sort: (m) => m.p95_seconds, render: (m) => `over ${duration(m.p95_seconds)}` },
                  { key: 'in', label: 'Tokens sent', numeric: true, sort: (m) => m.input_tokens ?? -1, render: (m) => tokens(m.input_tokens) },
                  { key: 'out', label: 'Tokens received', numeric: true, sort: (m) => m.output_tokens ?? -1, render: (m) => tokens(m.output_tokens) },
                  { key: 'error', label: 'Latest problem', render: (m) => (m.last_error ? modelError(m.last_error) : 'None') },
                ]} />
              )}
            </div>
          </div>
        )}
      </Load>
    </Section>
  )
}

const Workers = ({ view }: { view: SystemView }) => (
  <Section title="Workers">
    <Table caption="Workers seen in the last hour" rows={view.workers} rowKey={(w) => w.worker} empty="No worker has reported in the last hour." columns={[
      { key: 'worker', label: 'Worker', render: (w) => <code>{w.worker}</code> },
      { key: 'state', label: 'State', render: (w) => <Status small label={w.healthy ? { word: 'Responding', tone: 'good', icon: 'done' } : { word: 'Not responding', tone: 'attention', icon: 'alert' }} /> },
      { key: 'work', label: 'Does', render: (w) => w.queues.map(queueWord).join(', ') },
      { key: 'seen', label: 'Last seen', render: (w) => ago(w.seen_at, Date.parse(view.server_time)) },
    ]} />
  </Section>
)

const Temporal = ({ view }: { view: SystemView }) => (
  <Section title="Temporal" hint="Temporal is the engine that carries each run from step to step, repeats what fails and continues after a restart. Its dashboard shows every event of every run.">
    {view.temporal_url ? (
      <>
        <p>
          The dashboard is for looking only: to pause or stop a run, use the run’s own page, so it is checked and recorded. It lists the runs of every organization on this installation, by number and without their data.
          {view.temporal_history_seconds !== null && ` It keeps finished runs for ${duration(view.temporal_history_seconds)}; the timeline on a run’s page stays.`}
        </p>
        <a className="btn ops-more" href={view.temporal_url} target="_blank" rel="noreferrer">Open Temporal<Icon name="right" size={15} /></a>
      </>
    ) : view.temporal !== 'open' && <p>{WHY_NO_TEMPORAL[view.temporal]}</p>}
  </Section>
)
