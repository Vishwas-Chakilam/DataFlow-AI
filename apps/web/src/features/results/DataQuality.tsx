import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { queries } from '../../api/queries'
import type { CleaningView, ColumnProfile, MissingColumn, MissingnessView, ProfileView, Run } from '../../api/types'
import { useSession } from '../../app/session'
import { calendarDay, count, decimal, percent, plural } from '../../components/format'
import { Load, Note, Proportion } from '../../components/ui'
import { Table } from '../../components/Table'
import { Term } from '../../components/Term'
import { LOGICAL_TYPE } from '../../components/words'
import { exact, totalsAgree, unusable } from './logic'
import { Missing, More, Result, Section } from './parts'
import type { ControlTotal } from './queries'

export function DataQuality({ run }: { run: Run }) {
  const profile = useQuery(queries.profile(run.id))
  const cleaning = useQuery(queries.cleaning(run.id))
  const missing = useQuery(queries.missingness(run.id))
  return (
    <>
      <Section title="Cleaning" hint="Your uploaded file is never changed. These steps made a separate, cleaned copy.">
        <Load query={cleaning}>
          {(views) => (views.length === 0 ? <Missing run={run} kinds={['standardize', 'deduplicate']} /> : <Cleaning views={views} />)}
        </Load>
      </Section>
      <Section title="Gaps" hint="A value that does not apply is an answer, so it is counted apart from values that are missing.">
        <Result query={missing} run={run} kinds={['missing']}>{(view) => <Gaps view={view} />}</Result>
      </Section>
      <Section title="Columns">
        <Result query={profile} run={run} kinds={['profile']}>{(view) => <Columns view={view} />}</Result>
      </Section>
    </>
  )
}

function Cleaning({ views }: { views: CleaningView[] }) {
  const { can_access_raw: canSeeRows } = useSession()
  const rules = views.flatMap((v) => v.rules)
  const applied = rules.filter((r) => r.affected > 0)
  const examples = views.flatMap((v) => v.examples)
  const totals = views.flatMap((v) => v.totals ?? [])
  const survivor = views.find((v) => v.survivor_rule)?.survivor_rule
  const label = new Map(rules.map((r) => [r.rule_id, r.label]))
  return (
    <div className="stack">
      {survivor && <p>When an event repeats: {survivor}</p>}
      <Table caption="What cleaning changed" rows={applied} rowKey={(_, i) => String(i)} empty="Nothing needed changing." columns={[
        { key: 'label', label: 'Change', render: (r) => r.label, sort: (r) => r.label },
        { key: 'column', label: 'Column', render: (r) => r.column ?? 'All', sort: (r) => r.column ?? '' },
        { key: 'affected', label: 'Values or rows', numeric: true, render: (r) => count(r.affected), sort: (r) => r.affected },
        { key: 'share', label: 'Share', numeric: true, render: (r) => percent(r.affected, r.denominator), sort: (r) => r.affected / (r.denominator || 1) },
        { key: 'rule', label: 'Rule', render: (r) => <code>{r.rule_id}</code> },
      ]} />
      {totals.length > 0 && <Totals totals={totals} />}
      {canSeeRows ? examples.length > 0 && (
        <More title={`Examples of changed values (${count(examples.length)})`}><Table caption="Examples of changed values" rows={examples} rowKey={(_, i) => String(i)} columns={[
          { key: 'row', label: 'Row', render: (e) => count(e.row), sort: (e) => e.row },
          { key: 'column', label: 'Column', render: (e) => e.column, sort: (e) => e.column },
          { key: 'before', label: 'Before', render: (e) => <Value value={e.before} hidden={e.before === null && e.after === null} /> },
          { key: 'after', label: 'After', render: (e) => <Value value={e.after} hidden={e.before === null && e.after === null} /> },
          { key: 'why', label: 'Change', render: (e) => label.get(e.rule_id) ?? e.rule_id },
        ]} /></More>
      ) : <Note icon="lock">You need row-level data access to see example rows. All counts are shown.</Note>}
    </div>
  )
}

const Value = ({ value, hidden }: { value: string | null; hidden: boolean }) => (
  hidden ? <span className="muted">Hidden, sensitive</span> : value === null || value === '' ? <span className="muted">Empty</span> : <span className="cell-value">{value}</span>
)

function Totals({ totals }: { totals: ControlTotal[] }) {
  const withheld = totals.some((t) => !t.source)
  const sorted = totals.toSorted((a, b) => Number(!a.unit) - Number(!b.unit))
  return (
    <>
      <h3><Term name="totals">Totals to check against your system</Term></h3>
      <p className="hint">Sums of the usable values. In the file = <Term name="repeats">merged</Term> + <Term name="held back">held back</Term> + in the results.</p>
      <Table caption="Totals to check against your system" rows={sorted} rowKey={(t) => t.column} columns={[
        { key: 'column', label: 'Column', render: (t) => (t.unit ? `${t.column} (${t.unit})` : t.column) },
        { key: 'source', label: 'In the file', numeric: true, render: (t) => <Total value={t.source} /> },
        { key: 'merged', label: 'Merged', numeric: true, render: (t) => <Total value={t.merged} /> },
        { key: 'held', label: 'Held back', numeric: true, render: (t) => <Total value={t.held_back} /> },
        { key: 'analyzed', label: 'In the results', numeric: true, render: (t) => exact(t.analyzed) },
        { key: 'check', label: 'Check', render: (t) => ({ true: 'Adds up', false: 'Does not add up', null: '–' })[String(totalsAgree(t)) as 'true' | 'false' | 'null'] },
      ]} />
      {withheld && <p className="hint">Some totals are hidden because so few rows were removed that the difference would reveal their values.</p>}
    </>
  )
}
const Total = ({ value }: { value?: string | null }) => (value ? exact(value) : <span className="muted">Hidden</span>)

function Gaps({ view }: { view: MissingnessView }) {
  const [all, setAll] = useState(false)
  const withGaps = view.columns.filter((c) => unusable(c) + c.inapplicable > 0)
  const over = view.columns.filter((c) => c.exceeds_policy)
  return (
    <div className="stack">
      {over.length > 0 && (
        <Note tone="attention" icon="alert">
          {plural(over.length, 'column')} {over.length === 1 ? 'has' : 'have'} more than {percent(view.policy_limit)} of values missing, your organization’s limit: {over.map((c) => c.column).join(', ')}.
        </Note>
      )}
      <Table caption="Gaps by column" rows={all ? view.columns : withGaps} rowKey={(c) => c.column} empty="Every value is present." initialSort={{ key: 'share', descending: true }}
        columns={[
          { key: 'column', label: 'Column', render: (c) => c.column, sort: (c) => c.column },
          { key: 'share', label: 'Cannot be used', numeric: true, sort: (c) => unusable(c) / (c.denominator || 1), render: (c) => <GapBar column={c} /> },
          { key: 'missing', label: 'Missing', numeric: true, render: (c) => count(c.absent + c.unknown), sort: (c) => c.absent + c.unknown },
          { key: 'bad', label: 'Unreadable', numeric: true, render: (c) => count(c.invalid + c.ambiguous), sort: (c) => c.invalid + c.ambiguous },
          { key: 'na', label: 'Does not apply', numeric: true, render: (c) => count(c.inapplicable), sort: (c) => c.inapplicable },
          { key: 'treatment', label: 'What was done', render: (c) => c.treatment },
        ]}
        detail={(c) => ((c.by_group?.length ?? 0) > 0 ? <ByGroup column={c} /> : null)} />
      {withGaps.length < view.columns.length && (
        <p><button type="button" className="link" onClick={() => setAll(!all)}>{all ? 'Show only columns with gaps' : `Show all ${count(view.columns.length)} columns`}</button></p>
      )}
      <p className="hint">Measured on {plural(view.row_count, 'cleaned row')}. The cleaned data keeps gaps as gaps. If a model is trained, it fills them for itself only.</p>
    </div>
  )
}

function GapBar({ column }: { column: MissingColumn }) {
  const gaps = unusable(column)
  return (
    <span className="gap-bar">
      <Proportion total={column.denominator} label={`${percent(gaps, column.denominator)} of ${column.column}`} parts={[
        { label: 'Cannot be used', value: gaps, tone: 'missing' }, { label: 'Usable', value: column.denominator - gaps, tone: 'soft' },
      ]} />
      {percent(gaps, column.denominator)}
    </span>
  )
}

function ByGroup({ column }: { column: MissingColumn }) {
  return (
    <div className="by-group">
      <p className="hint">Share missing by {(column.group_label ?? 'group').toLowerCase()}</p>
      <ul>
        {(column.by_group ?? []).map((g) => (
          <li key={g.group}>
            <span>{g.group}</span>
            <Proportion total={g.total} label={`${g.group}: ${percent(g.missing, g.total)}`} parts={[{ label: 'Missing', value: g.missing, tone: 'missing' }, { label: 'Present', value: g.total - g.missing, tone: 'soft' }]} />
            <span className="num">{percent(g.missing, g.total)} <span className="muted">of {count(g.total)}</span></span>
          </li>
        ))}
      </ul>
    </div>
  )
}

const DAY = /^\d{4}-\d{2}-\d{2}/
const edge = (value: string) => (DAY.test(value) ? calendarDay(value) : Number.isFinite(Number(value)) ? decimal(Number(value)) : value)

function valuesOf(c: ColumnProfile): string {
  if (c.minimum && c.maximum) return `${edge(c.minimum)} to ${edge(c.maximum)}`
  if (c.top_values?.length) return c.top_values.slice(0, 3).map((v) => v.value).join(', ')
  return c.sensitivity && c.sensitivity !== 'none' ? 'Hidden' : '–'
}

function Columns({ view }: { view: ProfileView }) {
  return (
    <div className="stack">
      <dl className="facts">
        <dt>Rows read</dt><dd>{count(view.row_count)}, in {plural(view.column_count, 'column')}</dd>
        <dt>One row is</dt><dd>{view.grain === 'declared' ? 'One event, by the ID you chose' : 'Not known. No ID was chosen, so repeated rows were kept'}</dd>
        {view.time_column && view.time_start && view.time_end && <><dt>Period</dt><dd>{calendarDay(view.time_start)} to {calendarDay(view.time_end)}, by {view.time_column}</dd></>}
        {typeof view.labeled_rows === 'number' && <><dt>Known outcomes</dt><dd>{plural(view.labeled_rows, 'row')}{typeof view.minority_rows === 'number' && `, ${count(view.minority_rows)} in the rarer group`}</dd></>}
      </dl>
      <Table caption="Columns" rows={view.columns} rowKey={(c) => c.name}
        columns={[
          { key: 'name', label: 'Column', render: (c) => c.name, sort: (c) => c.position },
          { key: 'type', label: 'Read as', render: (c) => LOGICAL_TYPE[c.logical_type] ?? c.logical_type, sort: (c) => c.logical_type },
          { key: 'distinct', label: 'Different values', numeric: true, render: (c) => count(c.distinct_count), sort: (c) => c.distinct_count },
          { key: 'gaps', label: 'Missing', numeric: true, render: (c) => percent(c.null_count, view.row_count), sort: (c) => c.null_count },
          { key: 'values', label: 'Range or common values', render: valuesOf },
        ]}
        detail={(c) => <ColumnDetail column={c} rows={view.row_count} />} />
    </div>
  )
}

function ColumnDetail({ column: c, rows }: { column: ColumnProfile; rows: number }) {
  const lines: [string, string][] = [['Sure of the type', percent(c.type_confidence)]]
  if (typeof c.median === 'number') lines.push(['Typical value (median)', decimal(c.median)])
  if (c.invalid_count) lines.push(['Do not fit the type', count(c.invalid_count)])
  if (c.ambiguous_date_count) lines.push(['Dates that can be read two ways', count(c.ambiguous_date_count)])
  if (c.leading_zero_count) lines.push(['Leading zeros kept', count(c.leading_zero_count)])
  if (c.top_values?.length) lines.push(['Most common', c.top_values.map((v) => `${v.value} (${percent(v.count, rows)})`).join(', ')])
  if (c.sensitivity_reason) lines.push(['Values hidden', c.sensitivity_reason])
  if (c.note) lines.push(['Note', c.note])
  return <dl className="facts">{lines.map(([k, v]) => <div key={k} className="fact-pair"><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
}
