import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { queries } from '../../api/queries'
import type { AboutView, Meaning, Run } from '../../api/types'
import { useSession } from '../../app/session'
import { calendarDay, compact, percent, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Table } from '../../components/Table'
import { Term } from '../../components/Term'
import { Dialog, ErrorNote, Field, Note } from '../../components/ui'
import { canEdit } from '../../components/words'
import { ChartCard } from './Chart'
import { More, Section } from './parts'
import { useAnswer, type Correction } from './useAnswer'

export const USE: Record<Meaning['use'], string> = {
  add_up: 'Number, can be added up', average: 'Number, only averaged', group: 'Groups', date: 'Date', ignore: 'Not used in charts', hidden: 'Never shown',
}
const withUnit = (value: number, unit: string | null | undefined) => `${compact(value)}${unit === '%' ? '%' : unit ? ` ${unit}` : ''}`

/** Short facts, used on the overview and in the report. */
export function AboutFacts({ about, onCorrect }: { about: AboutView; onCorrect?: () => void }) {
  return (
    <dl className="about-facts">
      <div>
        <dt>One row is</dt>
        <dd>{about.row_meaning ?? 'not known yet'}</dd>
        <dd className="hint">{about.row_guessed && about.row_meaning ? 'A guess. ' : ''}{about.row_why}{onCorrect && <> <button type="button" className="link" onClick={onCorrect}>{about.row_guessed ? 'Say what it is' : 'Change'}</button></>}</dd>
      </div>
      <div>
        <dt>Size</dt>
        <dd>{plural(about.row_count, 'row')}</dd>
        <dd className="hint">{plural(about.column_count, 'column')}, after cleaning</dd>
      </div>
      <div>
        <dt>Period</dt>
        <dd>{about.time_start && about.time_end ? `${calendarDay(about.time_start)} to ${calendarDay(about.time_end)}` : 'No dates'}</dd>
        <dd className="hint">{about.time_label ? `By “${about.time_label}”` : 'No column says when things happened'}</dd>
      </div>
      <div>
        <dt>How complete</dt>
        <dd>{percent(about.complete_share)} filled in</dd>
        <dd className="hint">{about.gaps?.[0] ? `Most gaps: ${about.gaps.slice(0, 2).map((g) => `${g.label} (${percent(g.share)} empty)`).join(', ')}` : 'Every value is present'}</dd>
      </div>
    </dl>
  )
}

export function AboutAmounts({ about }: { about: AboutView }) {
  const amounts = about.amounts ?? []
  if (amounts.length === 0) return null
  return (
    <Table caption="Main amounts" rows={amounts} rowKey={(a) => a.column} columns={[
      { key: 'label', label: 'Main amounts', render: (a) => a.label },
      { key: 'total', label: 'Total', numeric: true, render: (a) => (typeof a.total === 'number' ? withUnit(a.total, a.unit) : <span className="muted">Not added up</span>) },
      { key: 'typical', label: 'Typical value', numeric: true, render: (a) => withUnit(a.typical, a.unit) },
      { key: 'range', label: 'Middle half', numeric: true, render: (a) => `${compact(a.middle_low)} to ${withUnit(a.middle_high, a.unit)}` },
    ]} />
  )
}

export function About({ run }: { run: Run }) {
  const insights = useQuery(queries.insights(run.id))
  const edit = canEdit(useSession().role)
  const [asking, setAsking] = useState<'row' | Meaning | null>(null)
  const again = useAnswer(run.id, () => setAsking(null))
  const about = insights.data?.about
  if (!about) {
    // Runs from before this summary existed can still get one, as long as their data is there.
    if (!insights.data || !edit) return null
    return (
      <Section title="What this data is about">
        <Note action={<button type="button" className="btn small" disabled={again.busy} onClick={() => again.send({ question: null })}>{again.busy ? 'Working it out' : 'Work it out'}</button>}>This run finished before summaries like this were made.</Note>
        {again.error ? <ErrorNote error={again.error} /> : again.answer?.status === 'failed' && <Note tone="attention" icon="alert">{again.answer.error_message}</Note>}
      </Section>
    )
  }
  const failed = again.answer?.status === 'failed' ? again.answer.error_message : null
  const meanings = about.meanings ?? []
  const guesses = meanings.filter((m) => m.guessed).length
  return (
    <Section title="What this data is about">
      <div className="stack">
        <AboutFacts about={about} onCorrect={edit ? () => setAsking('row') : undefined} />
        <AboutAmounts about={about} />
        {(about.amounts?.length ?? 0) > 0 && <p className="hint">The <Term name="typical">typical value</Term> is the one in the middle, and the middle half is the <Term name="usual range">usual range</Term>.</p>}
        {(about.groups?.length ?? 0) > 0 && <p><span className="muted">Main groups to compare:</span> {about.groups!.join(', ')}</p>}
        {(about.charts?.length ?? 0) > 0 && <div className="chart-grid">{about.charts!.map((c) => <ChartCard key={c.id} chart={c} />)}</div>}
        <More title={`What each column means${guesses ? ` (${plural(guesses, 'guess', 'guesses')} from the names)` : ''}`}>
          <Table caption="What each column means" rows={meanings} rowKey={(m) => m.column} columns={[
            { key: 'label', label: 'Name shown', render: (m) => m.label, sort: (m) => m.label },
            { key: 'column', label: 'Column in the file', render: (m) => <span className="wrap">{m.column}</span> },
            { key: 'use', label: 'Used as', sort: (m) => m.use, render: (m) => <>{USE[m.use]}{m.unit && `, in ${m.unit}`}<span className="hint block">{m.guessed && <strong>Guess. </strong>}{m.why}</span></> },
            ...(edit ? [{ key: 'change', label: '', render: (m: Meaning) => m.use !== 'hidden' && <button type="button" className="btn small" aria-label={`Correct ${m.label}`} onClick={() => setAsking(m)}>Correct</button> }] : []),
          ]} />
        </More>
      </div>
      {asking && (
        <Dialog title={asking === 'row' ? 'What is one row?' : `What is “${asking.column}”?`} onClose={() => setAsking(null)}>
          {asking === 'row' ? <RowForm about={about} busy={again.busy} onSave={(correction) => again.send({ correction })} /> : <ColumnForm meaning={asking} busy={again.busy} onSave={(correction) => again.send({ correction })} />}
          {again.busy && <Note tone="active" icon="ring">Saved. The findings are being worked out again.</Note>}
          {(again.error || failed) && (failed ? <Note tone="attention" icon="alert">{failed}</Note> : <ErrorNote error={again.error} />)}
          <p className="hint">This is kept for the dataset and used in its later runs. It changes names and charts, never your file.</p>
        </Dialog>
      )}
    </Section>
  )
}

interface FormProps { busy: boolean; onSave: (correction: Correction) => void }

function RowForm({ about, busy, onSave }: FormProps & { about: AboutView }) {
  const [text, setText] = useState(about.row_meaning ?? '')
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); onSave({ row_meaning: text.trim() || null }) }}>
      <Field label="Each row is" hint="In your own words. Leave it empty to go back to the guess.">{(p) => <input {...p} maxLength={120} placeholder="one paid invoice" value={text} onChange={(e) => setText(e.target.value)} />}</Field>
      <div className="actions"><button type="submit" className="btn primary" disabled={busy}>Save</button></div>
    </form>
  )
}

const CHOICES = [
  ['add_up', 'A quantity that can be added up, such as sales or hours'], ['average', 'A level that cannot be added up, such as a price or a rate'],
  ['group', 'A code or a group, even if it looks like a number'], ['ignore', 'Nothing to show in charts'],
] as const

function ColumnForm({ meaning: m, busy, onSave }: FormProps & { meaning: Meaning }) {
  const [label, setLabel] = useState(m.label)
  const [unit, setUnit] = useState(m.unit ?? '')
  const [use, setUse] = useState(m.use)
  const number = m.use === 'add_up' || m.use === 'average' || use === 'add_up' || use === 'average'
  const save = () => onSave({ columns: { [m.column]: { label: label.trim() || null, unit: unit.trim() || null, use: use === 'date' || use === 'hidden' ? null : use } } })
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); save() }}>
      <Field label="Name to show">{(p) => <input {...p} maxLength={80} value={label} onChange={(e) => setLabel(e.target.value)} />}</Field>
      {m.use !== 'date' && (
        <Field label="It is" hint={m.why}>
          {(p) => <select {...p} value={use} onChange={(e) => setUse(e.target.value as Meaning['use'])}>{CHOICES.map(([value, text]) => <option key={value} value={value}>{text}</option>)}</select>}
        </Field>
      )}
      {number && <Field label="Unit" optional>{(p) => <input {...p} maxLength={20} placeholder="Such as USD, days or kg" value={unit} onChange={(e) => setUnit(e.target.value)} />}</Field>}
      <div className="actions">
        <button type="submit" className="btn primary" disabled={busy}>Save</button>
        <button type="button" className="btn quiet" disabled={busy} onClick={() => onSave({ columns: { [m.column]: null } })}><Icon name="undo" size={16} />Back to the guess</button>
      </div>
    </form>
  )
}
