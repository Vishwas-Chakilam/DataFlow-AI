import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import type { Plugin, PluginDetail } from '../../api/types'
import { useSession } from '../../app/session'
import { ago, factValue, humanize, plural } from '../../components/format'
import { Icon } from '../../components/Icon'
import { CopyBlock, Dialog, Empty, ErrorNote, Field, Load, Note, PageHead, Segmented, Status } from '../../components/ui'
import { canAdminister } from '../../components/words'
import { OFF, ON } from '../skills/SkillsPage'
import '../skills/skills.css'

const contents = (p: Plugin) => [p.skill_id && '1 skill', p.presets.length > 0 && plural(p.presets.length, 'preset option'), p.template_id && '1 workflow'].filter(Boolean).join(', ')

export function PluginsPage() {
  const admin = canAdminister(useSession().role)
  const plugins = useQuery(queries.plugins())
  const [open, setOpen] = useState<string | null>(null)
  const [installing, setInstalling] = useState(false)
  return (
    <div className="page">
      <title>Plugins · DataFlowAI</title>
      <PageHead title="Plugins" lead="Ready-made ways of working: one small file with a skill, preset options for the stages, and sometimes a workflow.">
        {admin && <button type="button" className="btn primary" onClick={() => setInstalling(true)}><Icon name="plus" size={16} />Install a plugin</button>}
      </PageHead>
      <Note icon="lock">Nothing in a plugin runs. It holds text and options only, and a file with code or an unknown field is refused.</Note>
      <Load query={plugins} rows={4}>
        {({ items, options, max_plugins, starter }) => (
          <>
            <section className="section">
              <header><h2>Installed</h2><p className="hint">{admin ? `Up to ${max_plugins}. Preset options apply to every run that Luna plans, also with the built-in rules.` : 'Your admin sets these up. Their preset options apply to every run that Luna plans.'}</p></header>
              {items.length === 0
                ? <Empty icon="plugin" title="No plugins yet" action={admin && <button type="button" className="btn" onClick={() => setInstalling(true)}>Install a plugin</button>}>{admin ? 'Upload a plugin file, or start from the example.' : 'Plugins your admin installs will appear here.'}</Empty>
                : (
                  <ul className="rows skill-rows">
                    {items.map((p) => (
                      <li key={p.id}>
                        <span className="tile"><Icon name="plugin" /></span>
                        <div className="grow">
                          <p className="title">{p.name}</p>
                          <p className="skill-what">{p.description}</p>
                          <p className="sub">Version {p.version}. {contents(p)}. Installed by {p.installed_by}, {ago(p.updated_at)}</p>
                        </div>
                        <Status label={p.enabled ? ON : OFF} small />
                        <button type="button" className="btn small" aria-label={`Open ${p.name}`} onClick={() => setOpen(p.id)}>Open</button>
                      </li>
                    ))}
                  </ul>
                )}
            </section>
            <details className="more"><summary>What a preset may change ({options.length})</summary>
              <p className="hint">Your organization’s rules still win. A plugin can never turn a check off.</p>
              <ul className="rows">{options.map((o) => <li key={o.stage + o.option}><span className="grow">{humanize(o.stage)}: {humanize(o.option).toLowerCase()}</span><span className="sub">{o.rule}</span></li>)}</ul>
            </details>
            {installing && <InstallDialog starter={starter} onClose={() => setInstalling(false)} />}
          </>
        )}
      </Load>
      {open && <PluginSheet id={open} admin={admin} onClose={() => setOpen(null)} />}
    </div>
  )
}

function useRefresh() {
  const client = useQueryClient()
  return () => Promise.all([['plugins'], ['skills'], ['templates']].map((queryKey) => client.invalidateQueries({ queryKey })))
}

function InstallDialog({ replaces, starter, onClose }: { replaces?: PluginDetail; starter?: string; onClose: () => void }) {
  const refresh = useRefresh()
  const [from, setFrom] = useState<'file' | 'text'>('file')
  const [file, setFile] = useState<File | null>(null)
  const [text, setText] = useState(replaces?.manifest ?? '')
  const install = useMutation({
    mutationFn: async () => call(api.POST('/api/v1/plugins', { body: { manifest: from === 'file' ? await file!.text() : text, replaces: replaces?.id, expected_revision: replaces?.revision } })),
    onSuccess: async () => { await refresh(); onClose() },
  })
  const ready = from === 'file' ? Boolean(file) : Boolean(text.trim())
  const problems = Object.entries(fieldErrors(install.error))
  return (
    <Dialog title={replaces ? `Update ${replaces.name}` : 'Install a plugin'} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (ready) install.mutate() }}>
        <p className="muted">{replaces ? 'The name in the file must stay the same.' : 'It is switched on right away. Install only plugins from people you trust: their text guides Luna.'}</p>
        <Segmented name="from" legend="Install from" hideLegend value={from} onChange={(value) => { setFrom(value); install.reset() }} options={[{ value: 'file', label: 'A file' }, { value: 'text', label: replaces ? 'Edit the text' : 'Pasted text' }]} />
        {from === 'file' ? (
          <Field label="Plugin file (YAML or JSON)">{(p) => <input {...p} type="file" accept=".yaml,.yml,.json" onChange={(e) => { setFile(e.target.files?.[0] ?? null); install.reset() }} />}</Field>
        ) : <>
          <Field label="Plugin file">{(p) => <textarea {...p} className="skill-edit" rows={12} spellCheck={false} value={text} onChange={(e) => { setText(e.target.value); install.reset() }} />}</Field>
          {starter && !text && <div className="actions"><button type="button" className="btn small" onClick={() => setText(starter)}>Start from the example</button></div>}
        </>}
        {install.isError && <ErrorNote error={install.error} />}
        {problems.length > 1 && <ul className="skill-problems">{problems.map(([field, message]) => <li key={field}>{field && <code>{field}</code>} {message}</li>)}</ul>}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!ready || install.isPending}>{replaces ? 'Update' : 'Install'}</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}

function PluginSheet({ id, admin, onClose }: { id: string; admin: boolean; onClose: () => void }) {
  const plugin = useQuery(queries.plugin(id))
  const [updating, setUpdating] = useState(false)
  if (updating && plugin.data) return <InstallDialog replaces={plugin.data} onClose={() => setUpdating(false)} />
  return <Dialog title={plugin.data?.name ?? 'Plugin'} sheet onClose={onClose}><Load query={plugin}>{(p) => <Detail plugin={p} admin={admin} onUpdate={() => setUpdating(true)} onClose={onClose} />}</Load></Dialog>
}

function Detail({ plugin: p, admin, onUpdate, onClose }: { plugin: PluginDetail; admin: boolean; onUpdate: () => void; onClose: () => void }) {
  const refresh = useRefresh()
  const [removing, setRemoving] = useState(false)
  const turn = useMutation({
    mutationFn: () => call(api.PUT('/api/v1/plugins/{plugin_id}/enabled', { params: { path: { plugin_id: p.id } }, body: { enabled: !p.enabled, expected_revision: p.revision } })),
    onSuccess: refresh,
  })
  const remove = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/plugins/{plugin_id}', { params: { path: { plugin_id: p.id }, query: { expected_revision: p.revision } } })),
    onSuccess: async () => { onClose(); await refresh() },
  })
  return (
    <div className="stack">
      <p className="wrap">{p.description}</p>
      <p className="skill-state"><Status label={p.enabled ? ON : OFF} /> <span className="muted">Version {p.version}{p.publisher && `, by ${p.publisher} (as the file says; not verified)`}</span></p>
      {p.presets.length > 0 && <section><h3>Preset options</h3>
        <dl className="facts">{p.presets.map((o) => <div key={o.stage + o.option} className="plugin-preset"><dt>{o.stage_title}: {humanize(o.option).toLowerCase()}</dt><dd>{factValue(o.option, o.value)}</dd></div>)}</dl></section>}
      {p.skill_id && <p><Link to={`/skills/${p.skill_id}`}>Read its skill</Link></p>}
      {p.template_id && <p><Link to={`/workflows/${p.template_id}`}>Open its workflow</Link></p>}
      <details className="more"><summary>The plugin file</summary><CopyBlock text={p.manifest} label="Plugin file" /></details>
      {(turn.isError || remove.isError) && <ErrorNote error={turn.error ?? remove.error} />}
      {removing ? (
        <div className="stack" role="group" aria-label="Confirm removal">
          <p>Remove this plugin{p.skill_id && ' and its skill'}? {p.template_id && 'The workflow it added stays.'}</p>
          <div className="actions"><button type="button" className="btn danger primary" autoFocus disabled={remove.isPending} onClick={() => remove.mutate()}>Remove</button><button type="button" className="btn quiet" onClick={() => setRemoving(false)}>Keep it</button></div>
        </div>
      ) : (
        <div className="actions">
          {admin && <button type="button" className="btn" disabled={turn.isPending} onClick={() => turn.mutate()}>{p.enabled ? 'Turn off' : 'Turn on'}</button>}
          {admin && <button type="button" className="btn" onClick={onUpdate}>Update</button>}
          <a className="btn quiet" href={`/api/v1/plugins/${p.id}/export`} download>Export</a>
          {admin && <button type="button" className="btn quiet danger" onClick={() => { turn.reset(); setRemoving(true) }}>Remove</button>}
        </div>
      )}
      {!admin && <p className="hint">Your admin sets up plugins.</p>}
    </div>
  )
}
