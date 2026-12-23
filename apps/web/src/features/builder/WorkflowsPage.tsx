import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import { useSession } from '../../app/session'
import { ago, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, Empty, ErrorNote, Field, Load, Note, PageHead } from '../../components/ui'
import { canEdit } from '../../components/words'

export function WorkflowsPage() {
  const { role } = useSession()
  const editable = canEdit(role)
  const templates = useQuery(queries.templates())
  const [params, setParams] = useSearchParams()
  const [fromRun, fromRevision] = [params.get('from_run'), params.get('from_revision')]
  const [creating, setCreating] = useState(false)
  const close = () => { setCreating(false); setParams({}, { replace: true }) }
  const create = <button type="button" className="btn primary" onClick={() => setCreating(true)}><Icon name="plus" size={16} />New workflow</button>

  return (
    <div className="page">
      <title>Workflows · DataFlowAI</title>
      <PageHead title="Workflows" lead="A workflow is a fixed set of stages you can run on any file. Luna plans one for each run by itself, so you only need this to repeat or adjust a plan.">
        {editable && templates.data && templates.data.length > 0 && create}
      </PageHead>
      {(fromRun ?? fromRevision) && !editable && <Note tone="attention" icon="lock">Your role can view workflows but not make them. Ask an analyst in your organization.</Note>}
      <Load query={templates}>
        {(list) => list.length === 0 ? (
          <Empty icon="workflow" title="No workflows yet" action={editable && create}>
            {editable ? 'Start with the required stages here, or open a finished run and choose “Keep as a workflow”.' : 'Workflows that analysts make will appear here.'}
          </Empty>
        ) : (
          <ul className="rows">
            {list.map((t) => {
              const latest = t.revisions.toSorted((a, b) => b.number - a.number)[0]
              return (
                <li key={t.id}>
                  <span className="tile"><Icon name="workflow" /></span>
                  <div className="grow">
                    <Link className="title" to={`/workflows/${t.id}`}>{t.name}</Link>
                    <p className="sub">{plural(t.draft_graph.nodes.length, 'stage')}, changed {ago(t.updated_at)}</p>
                  </div>
                  <span className="muted">{latest ? `Revision ${latest.number} published` : 'Draft only'}</span>
                </li>
              )
            })}
          </ul>
        )}
      </Load>
      {editable && (creating || fromRun || fromRevision) && <NewWorkflowDialog fromRun={fromRun} fromRevision={fromRevision} onClose={close} />}
    </div>
  )
}

function NewWorkflowDialog({ fromRun, fromRevision, onClose }: { fromRun: string | null; fromRevision: string | null; onClose: () => void }) {
  const client = useQueryClient()
  const navigate = useNavigate()
  const { data: run } = useQuery({ ...queries.run(fromRun ?? ''), enabled: Boolean(fromRun) })
  const [typed, setTyped] = useState<string | null>(null)
  const name = typed ?? (run ? `Plan from ${run.dataset_name}`.slice(0, 120) : '')
  const box = useRef<HTMLInputElement>(null)
  useEffect(() => box.current?.focus(), []) // opening a dialog focuses its first button, so this comes after
  const create = useMutation({
    mutationFn: () => call(api.POST('/api/v1/templates', { body: { name: name.trim(), from_run_id: fromRun, from_revision_id: fromRevision } })),
    onSuccess: (template) => {
      client.setQueryData(queries.template(template.id).queryKey, template)
      void client.invalidateQueries({ queryKey: queries.templates().queryKey })
      void navigate(`/workflows/${template.id}`, { replace: true })
    },
  })
  return (
    <Dialog title="New workflow" onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate() }}>
        <p className="muted">
          {fromRun ? 'Starts as a copy of the stages and settings this run used. The run itself does not change.'
            : fromRevision ? 'Starts as a copy of the published revision.' : 'Starts with the two stages every workflow needs. You add the rest.'}
        </p>
        <Field label="Name">
          {(props) => <input {...props} ref={box} maxLength={120} value={name} placeholder="Monthly invoice check" onChange={(e) => setTyped(e.target.value)} />}
        </Field>
        {create.isError && <ErrorNote error={create.error} />}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!name.trim() || create.isPending}>Create workflow</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}
