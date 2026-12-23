import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { queries } from '../../api/queries'
import type { Skill } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Empty, Load, Note, PageHead, Status } from '../../components/ui'
import { canAdminister } from '../../components/words'
import { ImportDialog } from './ImportDialog'
import './skills.css'

export const ON = { word: 'On', tone: 'good', icon: 'done' } as const
export const OFF = { word: 'Off', tone: 'neutral', icon: 'pause' } as const

export function SkillsPage() {
  const { role, policy } = useSession()
  const admin = canAdminister(role)
  const skills = useQuery(queries.skills())
  const [importing, setImporting] = useState(false)
  return (
    <div className="page">
      <title>Skills · DataFlowAI</title>
      <PageHead title="Skills" lead="Written instructions that teach Luna how your organization works. Luna reads one when its description fits the data.">
        {admin && <>
          <button type="button" className="btn" onClick={() => setImporting(true)}><Icon name="upload" size={16} />Import</button>
          <Link className="btn primary" to="/skills/new"><Icon name="plus" size={16} />Add a skill</Link>
        </>}
      </PageHead>
      <SkillReach external={policy.allow_external_provider} />
      <Load query={skills} rows={6}>
        {({ items, built_in, max_skills, max_enabled }) => (
          <>
            <section className="section">
              <header><h2>Your organization’s skills</h2><p className="hint">{admin ? `Up to ${max_skills}, with ${max_enabled} on at once.` : 'Your admin sets these up. You can read them and choose which ones Luna may use when you start a run.'}</p></header>
              {items.length === 0
                ? <Empty icon="skill" title="No skills yet" action={admin && <Link className="btn" to="/skills/new">Add a skill</Link>}>{admin ? 'Give it a name, say when to use it, and write the steps. The form can start from an example.' : 'Skills your admin adds will appear here.'}</Empty>
                : <ul className="rows skill-rows">{items.map((s) => <Row key={s.id} skill={s} />)}</ul>}
            </section>
            <section className="section">
              <header><h2>Built in</h2><p className="hint">{plural(built_in.length, 'skill')} that come with Luna. They cannot be changed.</p></header>
              <ul className="rows skill-rows">
                {built_in.map((s) => (
                  <li key={s.name}><span className="tile"><Icon name="skill" /></span><div className="grow"><p className="title">{s.name}</p><p className="sub">{s.description}</p>
                    <details className="more"><summary>Read the instructions</summary><pre className="skill-text" tabIndex={0} aria-label={`Instructions of ${s.name}`}>{s.instructions}</pre></details></div></li>
                ))}
              </ul>
            </section>
          </>
        )}
      </Load>
      {importing && <ImportDialog onClose={() => setImporting(false)} />}
    </div>
  )
}

/** Honest about when a skill does something, and who gets to read it. */
export function SkillReach({ external }: { external: boolean }) {
  return external
    ? <Note>Luna follows these skills when it plans with an outside model. That model’s provider then receives the skill’s text, so keep secrets and personal details out of it. A skill never outranks your organization’s rules or the plan checks.</Note>
    : <Note tone="attention" icon="info">Your organization does not allow an outside planning model, so Luna plans with its built-in rules, and those cannot read skills. Skills saved here have no effect until that changes. To change how the built-in rules plan, use <Link to="/plugins">plugin presets</Link>.</Note>
}

const Row = ({ skill: s }: { skill: Skill }) => (
  <li>
    <span className="tile"><Icon name="skill" /></span>
    <div className="grow">
      <p className="title"><Link to={`/skills/${s.id}`}>{s.name}</Link></p>
      <p className="skill-what">{s.description}</p>
      <p className="sub">Version {s.version}, {ago(s.updated_at)} by {s.edited_by}{s.plugin && `. Part of the plugin ${s.plugin}`}</p>
    </div>
    <Status label={s.enabled ? ON : OFF} small />
  </li>
)
