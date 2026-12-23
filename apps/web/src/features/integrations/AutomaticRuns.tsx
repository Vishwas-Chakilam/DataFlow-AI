import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import type { DatasetVersion, Trigger } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, when } from '../../components/format'
import { Icon } from '../../components/Icon'
import { CopyBlock, Dialog, ErrorNote, Load, Note, Status } from '../../components/ui'
import { canBuild, canEdit } from '../../components/words'
import { FIRING, firingWord, nextWord, triggerWord, workWord } from './logic'
import { ConfirmDialog, HistoryDialog } from './parts'
import { EditTriggerDialog, NewTriggerDialog } from './TriggerDialog'
import './integrations.css'

interface Made { trigger: Trigger; token: string }

/** Analyses and imports of this project that start by themselves. */
export function AutomaticRuns({ projectId, versions }: { projectId: string; versions: DatasetVersion[] }) {
  const { role } = useSession()
  const edit = canEdit(role)
  const triggers = useQuery(queries.triggers(projectId))
  const sources = useQuery({ ...queries.sources(projectId), enabled: edit })
  const [adding, setAdding] = useState(false)
  const [made, setMade] = useState<Made | null>(null)
  const possible = edit && (versions.length > 0 || Boolean(sources.data?.length))
  if (triggers.data?.length === 0 && !possible) return null
  return (
    <section className="section">
      <header><h2>Automatic runs</h2>{possible && <button type="button" className="btn small" onClick={() => setAdding(true)}><Icon name="plus" size={15} />New automatic run</button>}</header>
      <Load query={triggers} rows={2}>
        {(list) => list.length === 0
          ? <p className="muted">Repeat an analysis every day or week, when new data arrives, or when another system asks for it.</p>
          : <ul className="rows in-rows">{list.map((t) => <Row key={t.id} trigger={t} edit={edit} build={canBuild(role)} onToken={setMade} />)}</ul>}
      </Load>
      {adding && <NewTriggerDialog projectId={projectId} versions={versions} onToken={setMade} onClose={() => setAdding(false)} />}
      {made && <TokenDialog made={made} onClose={() => setMade(null)} />}
    </section>
  )
}

function Row({ trigger: t, edit, build, onToken }: { trigger: Trigger; edit: boolean; build: boolean; onToken: (made: Made) => void }) {
  const client = useQueryClient()
  const [dialog, setDialog] = useState<'history' | 'edit' | 'remove' | 'token' | 'revoke' | null>(null)
  const params = { path: { trigger_id: t.id } }
  const refresh = () => client.invalidateQueries({ queryKey: ['triggers'] })
  const done = async () => { setDialog(null); await refresh() }
  const act = useMutation({
    mutationFn: async (action: 'run' | 'pause' | 'resume') => {
      if (action === 'run') await call(api.POST('/api/v1/triggers/{trigger_id}/run', { params }))
      else if (action === 'pause') await call(api.POST('/api/v1/triggers/{trigger_id}/pause', { params }))
      else await call(api.POST('/api/v1/triggers/{trigger_id}/resume', { params }))
    },
    onSuccess: refresh,
  })
  const remove = useMutation({ mutationFn: () => call(api.DELETE('/api/v1/triggers/{trigger_id}', { params })), onSuccess: done })
  const renew = useMutation({
    mutationFn: () => call(api.POST('/api/v1/triggers/{trigger_id}/token', { params })),
    onSuccess: async ({ token }) => { onToken({ trigger: t, token }); await done() },
  })
  const revoke = useMutation({ mutationFn: () => call(api.DELETE('/api/v1/triggers/{trigger_id}/token', { params })), onSuccess: done })
  const paused = t.status === 'paused'
  const last = t.last_firing
  const busy = last?.status === 'queued' || last?.status === 'running'
  const close = () => setDialog(null)
  return (
    <li>
      <span className="tile"><Icon name={paused ? 'pause' : 'clock'} /></span>
      <div className="grow">
        <p className="title">{t.name}</p>
        <p className="sub">{triggerWord(t)}. {workWord(t)}</p>
        {paused
          ? <p className="sub"><Status label={{ word: 'Paused', tone: 'attention', icon: 'pause' }} small /> {t.pause_reason}</p>
          : <p className="sub">{[nextWord(t), `Runs as ${t.owner}`].filter(Boolean).join('. ')}</p>}
        {last && <p className="sub" role="status">Last: <Status label={FIRING[last.status]} small /> {ago(last.created_at)}{last.run_id && <>, <Link to={`/runs/${last.run_id}`}>open the run</Link></>}</p>}
        {last?.reason && !paused && <p className="sub">{last.reason}</p>}
        {act.isError && <ErrorNote error={act.error} />}
      </div>
      <div className="in-actions">
        {edit && !paused && <button type="button" className="btn small" aria-label={`Run ${t.name} now`} disabled={busy || act.isPending} onClick={() => act.mutate('run')}>Run now</button>}
        {edit && (paused
          ? <button type="button" className="btn small" aria-label={`Resume ${t.name}`} title="It then runs with your permissions" disabled={act.isPending} onClick={() => act.mutate('resume')}>Resume</button>
          : <button type="button" className="btn small quiet" aria-label={`Pause ${t.name}`} disabled={act.isPending} onClick={() => act.mutate('pause')}>Pause</button>)}
        <button type="button" className="btn small quiet" aria-label={`History of ${t.name}`} onClick={() => setDialog('history')}>History</button>
        {edit && <button type="button" className="btn small quiet" aria-label={`Change ${t.name}`} onClick={() => setDialog('edit')}>Change</button>}
        {build && t.kind === 'api' && <button type="button" className="btn small quiet" aria-label={`New token for ${t.name}`} onClick={() => { renew.reset(); setDialog('token') }}>New token</button>}
        {build && t.has_token && <button type="button" className="btn small quiet" aria-label={`Withdraw the token of ${t.name}`} onClick={() => { revoke.reset(); setDialog('revoke') }}>Withdraw token</button>}
        {edit && <button type="button" className="btn small quiet icon-only" aria-label={`Delete ${t.name}`} title="Delete" onClick={() => { remove.reset(); setDialog('remove') }}><Icon name="trash" size={16} /></button>}
      </div>
      {dialog === 'edit' && <EditTriggerDialog trigger={t} onClose={close} />}
      {dialog === 'history' && (
        <HistoryDialog title={`History of ${t.name}`} name={['firings', t.id]} empty="It has not started yet." onClose={close}
          load={(query) => call(api.GET('/api/v1/triggers/{trigger_id}/firings', { params: { ...params, query } }))}
          row={(f) => (
            <div className="grow">
              <Status label={FIRING[f.status]} small />
              <p className="sub">{when(f.created_at)}. {firingWord(f)}</p>
              {f.run_id && <Link to={`/runs/${f.run_id}`}>Open the run</Link>}
            </div>
          )} />
      )}
      {dialog === 'remove' && (
        <ConfirmDialog title={`Delete ${t.name}?`} action="Delete the automatic run" error={remove.error} busy={remove.isPending} onConfirm={() => remove.mutate()} onClose={close}>
          It stops, and its history{t.kind === 'api' && ' and token'} is removed. Runs it started stay.
        </ConfirmDialog>
      )}
      {dialog === 'token' && (
        <ConfirmDialog title="Make a new token?" action="Make a new token" keep="Cancel" error={renew.error} busy={renew.isPending} onConfirm={() => renew.mutate()} onClose={close}>
          {t.has_token ? 'The present token stops working at once. The other system needs the new one.' : 'The other system can then start this again.'}
        </ConfirmDialog>
      )}
      {dialog === 'revoke' && (
        <ConfirmDialog title="Withdraw the token?" action="Withdraw the token" error={revoke.error} busy={revoke.isPending} onConfirm={() => revoke.mutate()} onClose={close}>
          The other system can no longer start this. You can make a new token later.
        </ConfirmDialog>
      )}
    </li>
  )
}

function TokenDialog({ made: { trigger, token }, onClose }: { made: Made; onClose: () => void }) {
  const example = `curl -X POST ${window.location.origin}/api/v1/triggers/${trigger.id}/call \\\n  -H "Authorization: Bearer $TOKEN" \\\n  -H "Idempotency-Key: a-new-value-for-each-start"`
  return (
    <Dialog title={`Token for ${trigger.name}`} onClose={onClose}>
      <div className="stack">
        <Note tone="attention" icon="lock">Copy it now. It is not shown again, and anyone who has it can start this run.</Note>
        <CopyBlock label="Token" text={token} />
        <p>The other system starts it like this. Repeating the same key does not start it twice.</p>
        <CopyBlock label="Example call" text={example} />
        <div className="actions"><button type="button" className="btn primary" onClick={onClose}>I have copied it</button></div>
      </div>
    </Dialog>
  )
}
