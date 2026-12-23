import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { queries } from '../../api/queries'
import type { Plan, Registry, Run } from '../../api/types'
import { factValue, humanize, when } from '../../components/format'
import { planChanges } from '../../components/graph'
import { Digest, Note } from '../../components/ui'
import { fallbackWord, plannerWord } from '../../components/words'
import { Decisions, More } from '../results/parts'
import { guidanceWords, madePlans, memoryWords } from './logic'

/** Why the plan looks the way it does, and every version it went through. */
export function PlanReasons({ run, registry, titleOf }: { run: Run; registry: Registry; titleOf: (id: string) => string }) {
  const plans = madePlans(run)
  const [latest] = plans
  if (!latest) {
    return <p className="muted">{run.finished_at ? 'The run ended before Luna planned it.' : 'Luna looks at the column profile first, then plans the rest. Its reasons appear here.'}</p>
  }
  if (latest.source === 'template') {
    return <p className="muted">This run follows version {latest.number} of a saved workflow, step by step. Luna did not change it.</p>
  }
  if (latest.source === 'models') {
    return <p className="muted">Someone chose this goal and these models, so the plan holds just the stages they need. Luna did not change it.</p>
  }
  // The check after cleaning often only says that nothing changed; the reasons are in the plan it kept.
  const main = plans.find((p) => p.source !== 'replan' && p.decisions.length > 0)
  const fallback = plans.find((p) => p.fallback_reason)?.fallback_reason
  return (
    <>
      <p className="muted">Planned by {plannerWord((main ?? latest).planner)}. It sees column types, counts and shares, never your values or column names.</p>
      {fallback && <Note tone="attention" icon="info">{fallbackWord(fallback)} The built-in rules made this plan instead.</Note>}
      <Remembered runId={run.id} />
      <Guided plan={main ?? latest} />
      {main && <details className="more" open><summary>Reasons for each choice ({main.decisions.length})</summary><Decisions items={main.decisions} /></details>}
      <div className="run-plans">
        {plans.map((plan) => <PlanVersion key={plan.id} plan={plan} before={run.plan_history.find((p) => p.digest === plan.previous_digest)} registry={registry} titleOf={titleOf} reasons={plan !== main} />)}
      </div>
    </>
  )
}

/** The memories Luna looked at for this plan, and which of them a reason in it rests on. */
function Remembered({ runId }: { runId: string }) {
  const { data } = useQuery(queries.runMemories(runId))
  if (!data?.length) return null
  const { title, groups } = memoryWords(data)
  return (
    <details className="more"><summary>{title}</summary>
      {groups.map((g) => (
        <section key={g.title} aria-label={g.title}>
          <h3>{g.title}</h3><p className="hint">{g.hint}</p>
          <ul className="rows">{g.items.map((m) => <li key={m.id}><div className="grow"><p>{m.text}</p><p className="sub">{m.why}</p></div></li>)}</ul>
        </section>
      ))}
      <p className="hint">Memories only help to explain and order choices. They never skip a check. <Link to="/memory">Open Memory</Link></p>
    </details>
  )
}

/** Your organization's own skills and plugin options, and what became of each in this plan. */
function Guided({ plan }: { plan: Plan }) {
  const given = guidanceWords(plan.guidance)
  if (given.length === 0) return null
  return <details className="more"><summary>Skills and plugins in this plan ({given.length})</summary><ul className="rows">{given.map(({ name, what }) => <li key={name + what}><div className="grow"><p className="title">{name}</p><p className="sub">{what}</p></div></li>)}</ul></details>
}

function PlanVersion({ plan, before, registry, titleOf, reasons }: { plan: Plan; before?: Plan; reasons: boolean; registry: Registry; titleOf: (id: string) => string }) {
  const changes = before ? planChanges(before.graph, plan.graph) : []
  const name = (id: string, kind: string) => { const known = titleOf(id); return known === humanize(id) ? registry.nodes.find((n) => n.kind === kind)?.title ?? known : known }
  return (
    <More title={`Plan ${plan.number}: ${plan.reason ?? 'planned'}`}>
      <div className="stack">
        <p className="hint">{when(plan.created_at)}. Fingerprint <Digest value={plan.digest} /></p>
        {plan.source === 'replan' && changes.length === 0 && <p>Luna checked the cleaned data and kept the plan.</p>}
        {changes.length > 0 && (
          <ul className="run-changes">
            {changes.map((c) => (
              <li key={c.id}>{c.change === 'added' ? 'Added' : c.change === 'removed' ? 'Removed' : 'Changed'} {name(c.id, c.kind)}
                {c.settings?.map((s) => <span className="hint" key={s.name}>{humanize(s.name)}: {factValue(s.name, s.before)} to {factValue(s.name, s.after)}</span>)}
              </li>
            ))}
          </ul>
        )}
        {reasons && plan.decisions.length > 0 && <Decisions items={plan.decisions} />}
        {plan.steps.length > 0 && (
          <div>
            <h3>What the planner did</h3>
            <ol className="run-steps">{plan.steps.map((s) => <li key={s.index}><span>{humanize(s.tool)}</span><span className="hint">{s.outcome === 'ok' ? '' : `${humanize(s.outcome)}. `}{s.detail}</span></li>)}</ol>
          </div>
        )}
      </div>
    </More>
  )
}
