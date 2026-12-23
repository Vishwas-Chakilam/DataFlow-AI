import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import type { Alert, AlertRule } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, ErrorNote, Field, Load } from '../../components/ui'
import { canAdminister } from '../../components/words'
import { Section } from '../results/parts'
import { alertText, RULE, ruleName } from './system'

export function Alerts() {
  const alerts = useQuery(queries.alerts())
  const { role } = useSession()
  const [editing, setEditing] = useState(false)
  const admin = canAdminister(role)
  return (
    <Section title="Alerts" aside={alerts.data && <button type="button" className="btn small" onClick={() => setEditing(true)}>{admin ? 'Set up alerts' : 'See the rules'}</button>}>
      <Load query={alerts} rows={2}>
        {({ alerts: all, rules }) => {
          const open = all.filter((a) => !a.resolved_at)
          const closed = all.filter((a) => a.resolved_at)
          const on = rules.filter((r) => r.enabled).length
          return (
            <>
              {open.length > 0 ? <ul className="rows">{open.map((a) => <Open key={a.id} alert={a} />)}</ul>
                : on > 0 ? <p className="muted">Nothing needs attention. {plural(on, 'rule is', 'rules are')} watching.</p>
                  : <p className="muted">No alert rule is on. {admin ? 'Set up alerts to be told about stuck work, repeated failures and parts that stop working.' : 'An admin can turn them on.'}</p>}
              {closed.length > 0 && (
                <details className="ops-more">
                  <summary>{plural(closed.length, 'alert')} closed in the last 7 days</summary>
                  <ul className="rows">{closed.map((a) => <li key={a.id}><div className="grow"><p className="title">{ruleName(a)}</p><p className="sub">{alertText(a).text} Opened {ago(a.opened_at)}, closed {ago(a.resolved_at!)}.</p></div></li>)}</ul>
                </details>
              )}
              {editing && <Rules rules={rules} admin={admin} onClose={() => setEditing(false)} />}
            </>
          )
        }}
      </Load>
    </Section>
  )
}

function Open({ alert }: { alert: Alert }) {
  const client = useQueryClient()
  const take = useMutation({
    mutationFn: () => call(api.POST('/api/v1/alerts/{alert_id}/acknowledge', { params: { path: { alert_id: alert.id } } })),
    onSuccess: () => client.invalidateQueries({ queryKey: ['alerts'] }),
  })
  const { text, next, run } = alertText(alert)
  return (
    <li className="ops-alert">
      <span className="tone-problem"><Icon name="alert" /></span>
      <div className="grow">
        <p className="title">{ruleName(alert)}</p>
        <p>{text} {run ? <Link to={`/runs/${run}/timeline`}>{next}</Link> : next}</p>
        <p className="sub">Opened {ago(alert.opened_at)}.{alert.acknowledged_at && ` ${alert.acknowledged_by ?? 'Someone'} is looking at it.`} It closes by itself once the cause is gone.</p>
        {take.error && <ErrorNote error={take.error} />}
      </div>
      {!alert.acknowledged_at && <button type="button" className="btn small" disabled={take.isPending} onClick={() => take.mutate()}>I’m on it</button>}
    </li>
  )
}

function Rules({ rules, admin, onClose }: { rules: AlertRule[]; admin: boolean; onClose: () => void }) {
  return (
    <Dialog title={admin ? 'Set up alerts' : 'Alert rules'} onClose={onClose} sheet>
      <p className="muted">Alerts appear on this page and beside System in the menu, for developers and admins.</p>
      {rules.map((r) => <RuleForm key={r.kind} rule={r} admin={admin} />)}
    </Dialog>
  )
}

function RuleForm({ rule, admin }: { rule: AlertRule; admin: boolean }) {
  const client = useQueryClient()
  const [limit, setLimit] = useState(String(rule.threshold))
  const save = useMutation({
    mutationFn: (enabled: boolean) => call(api.PUT('/api/v1/alerts/rules/{kind}', { params: { path: { kind: rule.kind } }, body: { enabled, threshold: Number(limit) } })),
    onSuccess: () => client.invalidateQueries({ queryKey: ['alerts'] }),
  })
  const words = RULE[rule.kind]
  const number = Number(limit)
  const wrong = !Number.isInteger(number) || number < rule.least || number > rule.most
  const error = wrong ? `Choose a whole number from ${rule.least} to ${rule.most}.` : fieldErrors(save.error).threshold
  const fixed = !admin || !rule.available
  return (
    <form className="ops-rule" onSubmit={(e) => { e.preventDefault(); if (!wrong) save.mutate(rule.enabled) }}>
      <div><h3>{ruleName(rule)}</h3><p className="hint">{words?.means}</p></div>
      {!rule.available ? <p className="hint">This watches parts that all organizations share. The organization that runs the installation can turn it on.</p> : (
        <div className="ops-rule-row">
          <Field label={words?.limit ?? 'Limit'} error={error}>{(p) => <input {...p} type="number" inputMode="numeric" min={rule.least} max={rule.most} value={limit} disabled={fixed} onChange={(e) => setLimit(e.target.value)} />}</Field>
          <label className="check-row"><input type="checkbox" checked={rule.enabled} disabled={fixed || wrong || save.isPending} onChange={(e) => save.mutate(e.target.checked)} />On</label>
          {admin && rule.threshold !== number && <button className="btn small" disabled={wrong || save.isPending}>Save</button>}
        </div>
      )}
      {save.error && !fieldErrors(save.error).threshold ? <ErrorNote error={save.error} /> : null}
    </form>
  )
}
