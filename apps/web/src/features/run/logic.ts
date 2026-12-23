import type { Command, Graph, MissingnessView, NodeView, Plan, Registry, Run, RunEvent, RunMemory } from '../../api/types'
import { count, humanize, percent, plural } from '../../components/format'
import { layout } from '../../components/graph'
import { ATTEMPT, ENDED_RUN, errorWord, NODE_STATE, RUN_STATUS, type Label } from '../../components/words'
import { stageTitle } from '../builder/check'

/** Stage names, including stages a later plan removed, which the history still mentions. */
export function titles(run: Run, registry: Registry): (nodeId: string) => string {
  const plans = [run.plan, ...run.plan_history.toReversed()]
  return (id) => {
    const plan = plans.find((p) => p.graph.nodes.some((n) => n.id === id))
    return plan ? stageTitle(plan.graph, registry, id) : humanize(id)
  }
}

/** The stage most worth looking at: what needs a person, then what is moving, then what went wrong, then the latest. */
export function focusStage(nodes: NodeView[]): string | null {
  const pick = (state: NodeView['state']) => nodes.find((n) => n.state === state)?.node_id
  const done = nodes.filter((n) => n.state === 'completed').toSorted((a, b) => (b.finished_at ?? '').localeCompare(a.finished_at ?? ''))
  return pick('waiting') ?? pick('active') ?? pick('failed') ?? done[0]?.node_id ?? nodes[0]?.node_id ?? null
}

/** Every stage that cannot run without this one. The closing summary runs either way. */
export function dependents(graph: Graph, id: string): string[] {
  const found = new Set<string>()
  const queue = [id]
  for (const from of queue) {
    for (const e of graph.edges ?? []) {
      const target = graph.nodes.find((n) => n.id === e.target)
      if (e.source !== from || !target || target.kind === 'publish' || found.has(target.id)) continue
      found.add(target.id)
      queue.push(target.id)
    }
  }
  return graph.nodes.filter((n) => found.has(n.id)).map((n) => n.id)
}

/** How many stages wide the drawing is. */
export const lanes = (graph: Graph) => new Set([...layout(graph).values()].map((p) => p.x)).size

export const hasResults = (run: Run) => run.status === 'completed' || run.status === 'completed_partial'
export const isLive = (run: Run) => !ENDED_RUN.has(run.status)

/** Deleting a dataset removes the evidence of its runs but keeps the record that they happened. */
export const wasDeleted = (run: Run) => !isLive(run) && run.nodes.some((n) => n.state === 'completed') && run.nodes.every((n) => !n.receipt)

const DOING: Record<Command, string> = { pause: 'Pausing', resume: 'Resuming', cancel: 'Stopping', approve: 'Approving', reject: 'Declining' }
const DONE: Record<Command, string> = { pause: 'Pause', resume: 'Resume', cancel: 'Stop', approve: 'Approval', reject: 'Decline' }

/** A command the server has taken but the run has not acted on yet. */
export function pendingCommand(run: Run): { action: Command; word: string } | null {
  const waiting = isLive(run) ? run.commands.findLast((c) => c.status === 'accepted') : undefined
  return waiting ? { action: waiting.action, word: DOING[waiting.action] } : null
}

export interface ReviewWords { question: string; approve: string; approveEffect: string; reject: string; rejectEffect: string }

/** What each choice does, in numbers from the stage itself. */
export function reviewWords(node: NodeView, after: string[], gaps?: MissingnessView | null): ReviewWords {
  const rows = node.receipt?.rows
  const rest = after.length ? `${after.join(', ')} will be skipped.` : 'No other stage depends on it.'
  const reject = { reject: 'Do not continue', rejectEffect: `${rest} Stages that do not need this one still finish, and you still get a summary.` }
  if (node.kind === 'deduplicate' && rows) {
    const held = rows.quarantined ?? 0
    return {
      question: `${plural(held, 'row')} share an event ID with another row but disagree on the facts. Continue without them?`,
      approve: `Continue with ${plural(held, 'row')} left out`,
      approveEffect: `The remaining ${plural(rows.output, 'row')} go on to the next stages. The ${count(held)} held back stay out of every result. They are not deleted.`,
      ...reject,
    }
  }
  if (node.kind === 'missing') {
    const over = (gaps?.columns ?? []).filter((c) => c.is_model_field && c.exceeds_policy)
    const named = over.map((c) => `${c.column} (${percent(c.absent + c.unknown + c.invalid + c.ambiguous, c.denominator)})`).join(', ')
    return {
      question: `${over.length ? `${named} ${over.length === 1 ? 'has' : 'have'}` : 'A field the model uses has'} more missing values than your organization’s limit${gaps ? ` of ${percent(gaps.policy_limit)}` : ''}. Use ${over.length === 1 || !over.length ? 'it' : 'them'} anyway?`,
      approve: 'Continue with these gaps',
      approveEffect: `No rows are left out${rows ? `: all ${count(rows.output)} go on` : ''}. Missing values stay marked as missing, and the model has to work around them.`,
      ...reject,
    }
  }
  return { question: node.reason ?? 'This stage needs a decision.', approve: 'Approve and continue', approveEffect: 'The stages that depend on it start.', ...reject }
}

export interface LogLine { seq: number; at: string; label: Label; text: string; stage?: string }

const NEUTRAL: Label = { word: '', tone: 'neutral', icon: 'info' }

/** One event as a sentence. Progress is left out: it is shown on the stage and would bury the rest. */
export function logLine(event: RunEvent, titleOf: (id: string) => string): LogLine | null {
  const { data, seq, created_at: at } = event
  const stage = typeof data.node_id === 'string' ? data.node_id : undefined
  const name = stage ? titleOf(stage) : ''
  // A turning icon means something is happening now, which a past event is not.
  const line = (label: Label, text: string): LogLine => ({ seq, at, label: label.icon === 'ring' ? { ...NEUTRAL, icon: 'play' } : label, text, stage })
  switch (event.type) {
    case 'run.status': {
      const label = RUN_STATUS[data.status as keyof typeof RUN_STATUS]
      return label ? line(label, `Run: ${label.word.toLowerCase()}`) : null
    }
    case 'node.state': {
      const label = NODE_STATE[data.state as keyof typeof NODE_STATE]
      if (!label) return null
      if (data.review === 'approved') return line(label, `${name}: a reviewer chose to continue`)
      if (data.review === 'rejected') return line(label, `${name}: a reviewer chose not to continue`)
      if (data.review === 'expired') return line(label, `${name}: nobody reviewed it in time`)
      if (data.state === 'active') return line(label, Number(data.attempt) > 1 ? `${name}: started again, attempt ${String(data.attempt)}` : `${name}: started`)
      if (data.state === 'completed' && data.status === 'pass_with_warnings') return line(label, `${name}: done, with something to note`)
      return line(label, `${name}: ${label.word.toLowerCase()}`)
    }
    case 'node.attempt':
      return line(ATTEMPT[String(data.outcome)] ?? NEUTRAL, `${name}: attempt ended. ${errorWord(String(data.error_code))}.`)
    case 'node.recovered':
      return line(ATTEMPT.recovered!, `${name}: its saved result was used after an interruption`)
    case 'plan.created':
      return line({ ...NEUTRAL, icon: 'workflow' }, data.source === 'replan'
        ? (data.changed ? 'Luna changed the plan after cleaning' : 'Luna checked the plan after cleaning and kept it') : 'Luna planned the rest of the run')
    case 'run.command': {
      const action = DONE[data.action as Command]
      return action ? line(NEUTRAL, `${action}: ${data.status === 'applied' ? 'done' : 'not accepted'}`) : null
    }
    default: return null
  }
}

/** Why there is a plan, newest first, leaving out the two fixed first stages. */
export const madePlans = (run: Run): Plan[] => run.plan_history.filter((p) => p.source !== 'bootstrap').toSorted((a, b) => b.number - a.number)

/** The memories Luna looked at for a plan, apart from those it used: only these gave the plan a reason. */
export function memoryWords(seen: RunMemory[]): { title: string; groups: { title: string; hint: string; items: RunMemory[] }[] } {
  const [used, rest] = [seen.filter((m) => m.used), seen.filter((m) => !m.used)]
  return {
    title: `Luna looked at ${plural(seen.length, 'memory', 'memories')} from earlier runs and used ${used.length || 'none'}`,
    groups: [
      { title: 'Used', hint: 'A reason in this plan rests on it.', items: used },
      { title: 'Looked at only', hint: 'It came from a similar file, but nothing in this plan rests on it.', items: rest },
    ].filter((g) => g.items.length > 0),
  }
}

const GUIDED: Record<string, string> = {
  read: 'Luna read this skill', offered: 'Offered; Luna did not need it', withheld: 'Not sent: it contained text the privacy guard stops', not_used: 'Not used and not sent: the built-in rules cannot read skills',
  sent: 'Sent to the outside model, but its plan was not used. The built-in rules made this plan', listed: 'Its name and description were sent to the outside model, but the built-in rules made this plan',
  maybe_sent: 'May have been sent to the outside model, which did not answer in time or failed. The built-in rules made this plan',
  applied: 'Set as the plugin asks', kept: 'Kept as the plugin set it, although the revised plan had changed it', limited: 'Set as far as your organization’s rules allow', dropped: 'Left out: it would have failed a check', stage_not_planned: 'Not needed: this stage is not in the plan',
}

/** The organization's own skills and plugin options in a plan, each with what became of it. */
export function guidanceWords(guidance: Plan['guidance']): { name: string; what: string }[] {
  const what = (item: Record<string, unknown>) => GUIDED[String(item.status)] ?? humanize(String(item.status))
  return [
    ...(guidance?.skills ?? []).map((s) => ({ name: `Skill ${String(s.name)}, version ${String(s.version)}`, what: what(s) })),
    ...(guidance?.presets ?? []).map((p) => ({ name: `Plugin ${String(p.plugin)}: ${humanize(String(p.stage)).toLowerCase()}, ${humanize(String(p.option)).toLowerCase()}`, what: what(p) })),
  ]
}
