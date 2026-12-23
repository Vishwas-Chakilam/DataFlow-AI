import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useReducer, useRef, useState, useSyncExternalStore } from 'react'
import { Link, useBlocker, useParams } from 'react-router'
import { api, call } from '../../api/client'
import { ApiError, diagnosticsOf } from '../../api/errors'
import { queries } from '../../api/queries'
import type { NodeSpec, Registry, Template } from '../../api/types'
import { useCurrentProject, useSession } from '../../app/session'
import { count, plural, when } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, Digest, ErrorNote, Field, Load, Note, Segmented, Status } from '../../components/ui'
import { canEdit } from '../../components/words'
import './builder.css'
import { AddStageDialog } from './AddStageDialog'
import { Canvas } from './Canvas'
import { estimate, isProblem, minutes, stageTitle, useCheck } from './check'
import { editorReducer, startEditor, tidy, type Edit } from './editor'
import { StageList } from './StageList'
import { Diagnostics, StagePanel } from './StagePanel'

const narrowScreen = window.matchMedia('(max-width: 820px)')
const watchNarrow = (change: () => void) => {
  narrowScreen.addEventListener('change', change)
  return () => narrowScreen.removeEventListener('change', change)
}

export function BuilderPage() {
  const { templateId = '' } = useParams()
  const template = useQuery(queries.template(templateId))
  const registry = useQuery(queries.registry())
  return (
    <Load query={template}>
      {(t) => <Load query={registry}>{(r) => <Builder key={t.id} template={t} registry={r} />}</Load>}
    </Load>
  )
}

/** Plans arrive laid out for another view, or without positions. Placing them is not an edit. */
const opened = ({ draft_graph, draft_revision }: Template) =>
  draft_revision === 1 || draft_graph.nodes.some((n) => !n.position) ? tidy(draft_graph) : draft_graph

function Builder({ template, registry }: { template: Template; registry: Registry }) {
  const { role } = useSession()
  const editable = canEdit(role)
  const project = useCurrentProject()
  const client = useQueryClient()
  const [editor, dispatch] = useReducer(editorReducer, template, (t) => startEditor(opened(t)))
  const [base, setBase] = useState({ revision: template.draft_revision, name: template.name })
  const [name, setName] = useState(template.name)
  const [selected, setSelected] = useState<string | null>(null)
  const [view, setView] = useState<'canvas' | 'list'>('canvas')
  const [versionId, setVersionId] = useState('')
  const [dialog, setDialog] = useState<'add' | 'revisions' | null>(null)
  const [refused, setRefused] = useState<string | null>(null)
  const narrow = useSyncExternalStore(watchNarrow, () => narrowScreen.matches)
  const addButton = useRef<HTMLButtonElement>(null)
  const checks = useRef<HTMLElement>(null)

  const { graph } = editor
  const datasets = useQuery({ ...queries.datasets(project?.id ?? ''), enabled: Boolean(project) })
  const versions = datasets.data?.filter((d) => d.status === 'ready') ?? []
  const version = versions.find((v) => v.id === versionId)
  const columns = version?.inspection?.columns ?? []
  const check = useCheck(graph, version)
  const diagnostics = useMemo(() => check.data?.diagnostics ?? [], [check.data])
  const problems = diagnostics.filter(isProblem)
  const cost = estimate(graph, registry, check.data)
  const dirty = editable && (graph !== editor.saved || name.trim() !== base.name)
  const node = graph.nodes.find((n) => n.id === selected)
  const latest = template.revisions.toSorted((a, b) => b.number - a.number)[0]

  const accept = (saved: Template) => {
    setBase({ revision: saved.draft_revision, name: saved.name })
    client.setQueryData(queries.template(saved.id).queryKey, saved)
    void client.invalidateQueries({ queryKey: queries.templates().queryKey })
  }
  const saveDraft = async () => {
    const sent = graph
    const saved = await call(api.PUT('/api/v1/templates/{template_id}/draft', {
      params: { path: { template_id: template.id } }, body: { expected_revision: base.revision, graph: sent, name: name.trim() || base.name },
    }))
    dispatch({ type: 'saved', graph: sent })
    setName(saved.name)
    accept(saved)
    return saved
  }
  const save = useMutation({ mutationFn: saveDraft })
  const publish = useMutation({
    mutationFn: async () => {
      const revision = dirty ? (await saveDraft()).draft_revision : base.revision
      const done = await call(api.POST('/api/v1/templates/{template_id}/publish', { params: { path: { template_id: template.id } }, body: { expected_revision: revision } }))
      accept(done)
      return { number: Math.max(...done.revisions.map((r) => r.number)), isNew: done.revisions.length > template.revisions.length }
    },
  })
  const busy = save.isPending || publish.isPending
  const failure = save.error ?? publish.error

  const reload = useMutation({
    mutationFn: () => client.fetchQuery({ ...queries.template(template.id), staleTime: 0 }),
    onSuccess: (theirs) => {
      dispatch({ type: 'load', graph: opened(theirs) })
      setBase({ revision: theirs.draft_revision, name: theirs.name })
      setName(theirs.name)
      setSelected(null)
      save.reset()
      publish.reset()
    },
  })
  const outdated = !busy && (template.draft_revision > base.revision || (failure instanceof ApiError && failure.status === 409))

  const edit = useCallback((change: Edit) => { setRefused(null); dispatch(change) }, [])
  const remove = () => {
    if (!node) return
    edit({ type: 'remove', id: node.id })
    setSelected(null)
    requestAnimationFrame(() => addButton.current?.focus())
  }
  const add = (spec: NodeSpec, after?: string) => {
    const known = new Set(graph.nodes.map((n) => n.id))
    const change: Edit = { type: 'add', spec, after, registry }
    edit(change)
    setSelected(editorReducer(editor, change).graph.nodes.find((n) => !known.has(n.id))?.id ?? null)
    setDialog(null)
  }

  useEffect(() => {
    if (!editable) return
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== 'z' && e.key.toLowerCase() !== 'y') return
      if (e.target instanceof HTMLElement && e.target.matches('input:not([type=checkbox]), textarea')) return // text boxes undo their own typing
      e.preventDefault()
      dispatch({ type: e.shiftKey || e.key.toLowerCase() === 'y' ? 'redo' : 'undo' })
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [editable])

  useEffect(() => {
    if (!dirty) return
    const warn = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty && currentLocation.pathname !== nextLocation.pathname)

  const runLink = (revisionId: string) => (project ? `/projects/${project.id}/new-run?workflow=${revisionId}` : '/')
  const listed = narrow || view === 'list'
  const panel = node && (
    <StagePanel key={node.id} graph={graph} registry={registry} node={node} columns={columns} editable={editable} edit={edit} onSelect={setSelected} onRemove={remove}
      diagnostics={diagnostics.filter((d) => d.node_id === node.id)} />
  )

  return (
    <div className="wf-page">
      <title>{`${name || base.name} · DataFlowAI`}</title>
      <header className="wf-head">
        <div className="wf-title">
          <Link className="link hint" to="/workflows"><span className="flip"><Icon name="right" size={13} /></span>Workflows</Link>
          {editable ? <input aria-label="Workflow name" className="wf-rename" maxLength={120} value={name} onChange={(e) => setName(e.target.value)} onBlur={() => { if (!name.trim()) setName(base.name) }} />
            : <h1>{template.name}</h1>}
          <p className="hint" role="status">
            {!editable ? 'You can look at this workflow. Everyone except viewers can change it' : save.isPending ? 'Saving' : dirty ? 'Unsaved changes' : 'All changes saved'}
            {latest ? `. Revision ${latest.number} is published.` : '. Nothing published yet.'}
          </p>
        </div>
        <div className="actions">
          {editable && (
            <>
              <button type="button" className="btn icon-only quiet" aria-label="Undo" title="Undo (Ctrl+Z)" disabled={editor.past.length === 0} onClick={() => dispatch({ type: 'undo' })}><Icon name="undo" /></button>
              <button type="button" className="btn icon-only quiet" aria-label="Redo" title="Redo (Ctrl+Shift+Z)" disabled={editor.future.length === 0} onClick={() => dispatch({ type: 'redo' })}><Icon name="redo" /></button>
            </>
          )}
          {template.revisions.length > 0 && <button type="button" className="btn" onClick={() => setDialog('revisions')}>Revisions</button>}
          {editable && (
            <>
              <button type="button" className="btn" disabled={!dirty || busy || outdated} onClick={() => { publish.reset(); save.mutate() }}>Save</button>
              <button type="button" className="btn primary" disabled={busy || outdated || problems.length > 0} title={problems.length ? 'Fix the problems first' : undefined}
                onClick={() => { save.reset(); publish.mutate() }}>Publish</button>
            </>
          )}
        </div>
      </header>

      {outdated ? (
        <Note tone="attention" icon="alert" action={<button type="button" className="btn small" disabled={reload.isPending} onClick={() => reload.mutate()}>Load their version</button>}>
          Someone else saved this workflow after you opened it{dirty ? ', so yours was not saved. Your changes are still on this page. Loading their version replaces them.' : '.'}
        </Note>
      ) : failure && (
        <div className="stack">
          <ErrorNote error={failure} />
          <Diagnostics items={diagnosticsOf(failure)} />
        </div>
      )}
      {reload.isError && <ErrorNote error={reload.error} />}
      {publish.isSuccess && !dirty && latest && (
        <Note tone="good" icon="done" action={<Link className="btn small primary" to={runLink(latest.id)}>Start a run</Link>}>
          {publish.data.isNew ? `Revision ${publish.data.number} is published. It will not change, even if you edit this workflow again.` : `Nothing changed since revision ${publish.data.number}, so no new revision was made.`}
        </Note>
      )}

      <div className="wf-bar">
        {!narrow && <Segmented name="view" legend="View" hideLegend value={view} onChange={setView} options={[{ value: 'canvas', label: 'Canvas' }, { value: 'list', label: 'List' }]} />}
        {editable && <button ref={addButton} type="button" className="btn small" onClick={() => setDialog('add')}><Icon name="plus" size={15} />Add stage</button>}
        {editable && !listed && <button type="button" className="btn small quiet" onClick={() => edit({ type: 'tidy' })}>Tidy up</button>}
        <button type="button" className="wf-check" onClick={() => { setSelected(null); if (narrow) checks.current?.scrollIntoView() }}>
          <span role="status">
            {check.isError ? <Status small label={{ word: 'Not checked', tone: 'attention', icon: 'alert' }} />
              : !check.current ? <Status small label={{ word: 'Checking', tone: 'active', icon: 'ring' }} />
                : problems.length ? <Status small label={{ word: plural(problems.length, 'problem'), tone: 'attention', icon: 'alert' }} />
                  : <Status small label={{ word: editable ? 'Ready to publish' : 'No problems', tone: 'good', icon: 'done' }} />}
          </span>
        </button>
      </div>

      <div className={listed ? 'wf-body listed' : 'wf-body'}>
        <div className="wf-main">
          {refused && !listed && <div className="wf-refused" role="alert"><Icon name="info" size={16} />{refused}</div>}
          {listed ? <StageList graph={graph} registry={registry} diagnostics={diagnostics} selected={selected} onSelect={setSelected} />
            : <Canvas graph={graph} registry={registry} diagnostics={diagnostics} selected={selected} onSelect={setSelected} editable={editable} edit={edit} onRefused={setRefused} />}
        </div>
        <aside ref={checks} className="wf-side" aria-label={node ? 'Stage' : 'Workflow'}>
          {node && !narrow ? (
            <>
              <header><h2>{stageTitle(graph, registry, node.id)}</h2><button type="button" className="btn icon-only quiet small" aria-label="Close stage" onClick={() => setSelected(null)}><Icon name="close" size={16} /></button></header>
              {panel}
            </>
          ) : (
            <div className="wf-stage-panel">
              <h2>Check</h2>
              {check.isError && <ErrorNote error={check.error} retry={() => void check.refetch()} />}
              <Field label="Check against a dataset" hint="Confirms that the columns named here exist. It is not saved with the workflow.">
                {(p) => (
                  <select {...p} value={versionId} onChange={(e) => setVersionId(e.target.value)}>
                    <option value="">No dataset</option>
                    {versions.map((v) => <option key={v.id} value={v.id}>{v.dataset_name}, version {v.number}</option>)}
                  </select>
                )}
              </Field>
              {check.data && diagnostics.length === 0 && <Note tone="good" icon="done">No problems found{version ? ` with ${version.dataset_name}` : ''}.</Note>}
              <ul className="wf-found">
                {[...problems, ...diagnostics.filter((d) => !isProblem(d))].map((d, i) => (
                  <li key={i}>
                    {d.node_id && <button type="button" className="link" onClick={() => setSelected(d.node_id ?? null)}>{stageTitle(graph, registry, d.node_id)}</button>}
                    <Diagnostics items={[d]} />
                  </li>
                ))}
              </ul>
              <dl className="facts">
                <dt>Stages</dt><dd>{count(graph.nodes.length)}</dd>
                <dt>Cost</dt><dd>{plural(cost.cost, 'unit')}</dd>
                <dt>Longest it may run</dt><dd>{minutes(cost.seconds)}</dd>
              </dl>
              <p className="hint">The time adds up every stage’s limit. Runs normally take far less.</p>
            </div>
          )}
        </aside>
      </div>

      {narrow && node && <Dialog sheet title={stageTitle(graph, registry, node.id)} onClose={() => setSelected(null)}>{panel}</Dialog>}
      {dialog === 'add' && <AddStageDialog graph={graph} registry={registry} after={selected} onAdd={add} onClose={() => setDialog(null)} />}
      {dialog === 'revisions' && (
        <Dialog title="Published revisions" onClose={() => setDialog(null)}>
          <p className="muted">A published revision never changes, so runs made from it can be repeated.</p>
          <ul className="rows">
            {template.revisions.toSorted((a, b) => b.number - a.number).map((r) => (
              <li key={r.id}>
                <div className="grow"><p className="title">Revision {r.number}</p><p className="sub">{when(r.created_at)} <Digest value={r.digest} /></p></div>
                {editable && <Link className="btn small quiet" to={`/workflows?from_revision=${r.id}`}>Copy</Link>}
                {editable && <Link className="btn small" to={runLink(r.id)}>Start a run</Link>}
              </li>
            ))}
          </ul>
        </Dialog>
      )}
      {blocker.state === 'blocked' && (
        <Dialog title="Leave without saving?" onClose={() => blocker.reset()}>
          <p>Your changes to this workflow are not saved yet.</p>
          <div className="actions">
            <button type="button" className="btn primary" disabled={save.isPending} onClick={() => save.mutate(undefined, { onSuccess: () => blocker.proceed(), onError: () => blocker.reset() })}>Save and leave</button>
            <button type="button" className="btn danger" onClick={() => blocker.proceed()}>Leave without saving</button>
            <button type="button" className="btn quiet" onClick={() => blocker.reset()}>Stay</button>
          </div>
        </Dialog>
      )}
    </div>
  )
}
