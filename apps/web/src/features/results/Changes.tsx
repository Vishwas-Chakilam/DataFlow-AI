import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import type { Run } from '../../api/types'
import { calendarDay, count, percent, when } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Empty, Load, Note } from '../../components/ui'
import { Table } from '../../components/Table'
import { LOGICAL_TYPE } from '../../components/words'
import { change, exact, exactChange, points, score3 } from './logic'
import { Section } from './parts'
import { comparisonQuery, type Comparison } from './queries'

const OUTCOME: Record<string, string> = { qualified: 'Passed', not_qualified: 'Did not pass', ineligible: 'Not enough evidence' }
const typeWord = (type: string) => (LOGICAL_TYPE[type] ?? type).toLowerCase()

export function Changes({ run }: { run: Run }) {
  const comparison = useQuery(comparisonQuery(run.id))
  return (
    <Load query={comparison}>
      {(view) => {
        if (view === null) return <Empty icon="info" title="Nothing to compare with">This run was not started from an earlier one.</Empty>
        return (
          <>
            <p className="lead">
              Compared with the run on <Link to={`/runs/${view.baseline.run_id}`}>{view.baseline.dataset_name}, version {view.baseline.dataset_version}</Link>
              {view.baseline.finished_at && `, finished ${when(view.baseline.finished_at)}`}.
            </p>
            {view.available ? <Compared view={view} /> : <Empty icon="info" title="The two runs cannot be compared">{view.reason}</Empty>}
          </>
        )
      }}
    </Load>
  )
}

const period = ([start, end]: (string | null)[]) => (start && end ? `${calendarDay(start)} to ${calendarDay(end)}` : null)

function Compared({ view }: { view: Comparison }) {
  const attention = view.attention ?? []
  const totals = view.totals ?? []
  const gaps = view.gaps ?? []
  const settings = view.settings_changed ?? []
  const [before, after] = [period(view.period_before ?? []), period(view.period_after ?? [])]
  return (
    <>
      <Section title="Check these first">
        {attention.length === 0 ? <Note tone="good" icon="done">No columns changed, and the file size is similar. Nothing needs checking before you use the new figures.</Note> : (
          <ul className="limits">{attention.map((line) => <li key={line}><Icon name="alert" size={16} />{line}</li>)}</ul>
        )}
      </Section>
      <Section title="Rows" hint={before && after && `Earlier data covers ${before}. This data covers ${after}.`}>
        <Table caption="Row counts in both runs" rows={view.counts ?? []} rowKey={(c) => c.key} columns={[
          { key: 'label', label: 'Rows', render: (c) => c.label },
          { key: 'before', label: 'Earlier', numeric: true, render: (c) => count(c.before) },
          { key: 'after', label: 'This run', numeric: true, render: (c) => count(c.after) },
          { key: 'change', label: 'Change', numeric: true, render: (c) => change(c.before, c.after) },
        ]} />
        {view.rows_balanced && <p className="hint">In both runs, the rows set aside, merged, held back and kept add up to the rows in the file.</p>}
      </Section>
      {totals.length > 0 && (
        <Section title="Totals to check against your system" hint="Sums over the rows in the results.">
          <Table caption="Totals in both runs" rows={totals} rowKey={(t) => t.column} columns={[
            { key: 'column', label: 'Column', render: (t) => (t.unit ? `${t.column} (${t.unit})` : t.column) },
            { key: 'before', label: 'Earlier', numeric: true, render: (t) => (t.before === null ? 'Not in file' : exact(t.before)) },
            { key: 'after', label: 'This run', numeric: true, render: (t) => (t.after === null ? 'Not in file' : exact(t.after)) },
            { key: 'change', label: 'Change', numeric: true, render: (t) => (t.unit_changed ? 'Units differ' : exactChange(t.before, t.after)) },
          ]} />
        </Section>
      )}
      <Section title="Columns"><ColumnChanges view={view} /></Section>
      <Section title="Gaps">
        {gaps.length === 0 ? <p className="muted">No column’s share of unusable values moved by 2 points or more.</p> : (
          <Table caption="Columns whose gaps changed" rows={gaps} rowKey={(g) => g.column} columns={[
            { key: 'column', label: 'Column', render: (g) => g.column },
            { key: 'before', label: 'Earlier', numeric: true, render: (g) => percent(g.before) },
            { key: 'after', label: 'This run', numeric: true, render: (g) => percent(g.after) },
            { key: 'change', label: 'Change', numeric: true, render: (g) => points(g.before, g.after) },
          ]} />
        )}
      </Section>
      {view.model && <ModelChange model={view.model} />}
      <Section title="Settings">
        {settings.length === 0 ? <p className="muted">Both runs used the same data and prediction settings.</p> : <ul className="limits">{settings.map((s) => <li key={s}><Icon name="alert" size={16} />{s}</li>)}</ul>}
      </Section>
      {(view.limits ?? []).map((l) => <p key={l} className="hint limits-note">{l}</p>)}
    </>
  )
}

function ColumnChanges({ view }: { view: Comparison }) {
  // A likely rename is one change, so its two names are not listed again as new and gone.
  const renames = view.possible_renames ?? []
  const added = (view.columns_added ?? []).filter((c) => !renames.some((r) => r.after === c))
  const removed = (view.columns_removed ?? []).filter((c) => !renames.some((r) => r.before === c))
  const lines: { key: string; term: string; text: string }[] = [
    ...renames.map((r) => ({ key: `r-${r.before}`, term: 'Maybe renamed', text: `${r.before} → ${r.after}. ${r.reason}` })),
    ...(view.columns_retyped ?? []).map((c) => ({ key: `t-${c.column}`, term: 'Read differently', text: `${c.column}: was ${typeWord(c.before)}, now ${typeWord(c.after)}` })),
    ...(added.length > 0 ? [{ key: 'added', term: 'New', text: added.join(', ') }] : []),
    ...(removed.length > 0 ? [{ key: 'removed', term: 'No longer there', text: removed.join(', ') }] : []),
  ]
  if (lines.length === 0) return <p className="muted">Both files have the same columns, read the same way.</p>
  return <dl className="facts">{lines.map((l) => <div key={l.key} className="fact-pair"><dt>{l.term}</dt><dd>{l.text}</dd></div>)}</dl>
}

function ModelChange({ model }: { model: NonNullable<Comparison['model']> }) {
  const outcome = (code: string | null) => (code ? OUTCOME[code] ?? code : 'No model')
  const rows = [
    { name: 'Result', before: outcome(model.outcome_before), after: outcome(model.outcome_after) },
    ...(model.score_before !== null || model.score_after !== null ? [{
      name: model.metric ? `Test score (${model.metric})` : 'Test score', before: model.score_before === null ? '–' : score3(model.score_before), after: model.score_after === null ? '–' : score3(model.score_after),
    }] : []),
  ]
  return (
    <Section title="Model" hint={model.note}>
      <Table caption="Model result in both runs" rows={rows} rowKey={(r) => r.name} columns={[
        { key: 'name', label: 'Model', render: (r) => r.name },
        { key: 'before', label: 'Earlier', numeric: true, render: (r) => r.before },
        { key: 'after', label: 'This run', numeric: true, render: (r) => r.after },
      ]} />
    </Section>
  )
}
