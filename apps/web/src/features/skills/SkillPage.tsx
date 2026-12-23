import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import { queries } from '../../api/queries'
import type { SkillDetail } from '../../api/types'
import { useSession } from '../../app/session'
import { when } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, Empty, ErrorNote, Field, Load, Note, PageHead, Status } from '../../components/ui'
import { canAdminister } from '../../components/words'
import { ImportDialog } from './ImportDialog'
import { skillName, splitSkill, type SkillText } from './skill'
import { OFF, ON, SkillReach } from './SkillsPage'
import './skills.css'

export function SkillPage() {
  const { skillId = '' } = useParams()
  const { role } = useSession()
  return <div className="page">{skillId !== 'new' ? <Existing key={skillId} id={skillId} /> : canAdminister(role) ? <New />
    : <Empty icon="lock" title="Your admin sets up skills" action={<Link className="btn" to="/skills">See the skills</Link>}>You can read them and choose them for a run.</Empty>}</div>
}

function New() {
  const { policy } = useSession()
  const { data } = useQuery(queries.skills())
  const client = useQueryClient()
  const navigate = useNavigate()
  const add = useMutation({
    mutationFn: (body: SkillText) => call(api.POST('/api/v1/skills', { body })),
    onSuccess: async (skill) => { await client.invalidateQueries({ queryKey: ['skills'] }); void navigate(`/skills/${skill.id}`, { replace: true }) },
  })
  return (
    <>
      <title>Add a skill · DataFlowAI</title>
      <PageHead title="Add a skill" lead="One skill for one job. It is switched on when you save it." />
      <SkillReach external={policy.allow_external_provider} />
      <SkillForm initial={{ name: '', description: '', instructions: '' }} example={data?.starter} action="Add skill" error={add.error} busy={add.isPending} onSubmit={add.mutate} onCancel={() => void navigate('/skills')} />
    </>
  )
}

function SkillForm({ initial, example, action, error, busy, onSubmit, onCancel }: {
  initial: SkillText; example?: string; action: string; error: unknown; busy: boolean; onSubmit: (skill: SkillText) => void; onCancel: () => void
}) {
  const [form, setForm] = useState(initial)
  const set = (patch: Partial<SkillText>) => setForm({ ...form, ...patch })
  const { name, description, text, body, instructions, ...other } = fieldErrors(error)
  const wrong = text ?? body ?? instructions
  const ready = Boolean(form.name.trim() && form.description.trim() && form.instructions.trim())
  const empty = !form.name && !form.description && !form.instructions
  return (
    <form className="stack skill-form" onSubmit={(e) => { e.preventDefault(); if (ready) onSubmit({ ...form, name: form.name.replace(/-+$/, '') }) }}>
      <Field label="Name" hint="Small letters, numbers and hyphens." error={name}>
        {(p) => <input {...p} maxLength={64} spellCheck={false} placeholder="invoice-review" value={form.name} onChange={(e) => set({ name: skillName(e.target.value) })} />}
      </Field>
      <Field label="Description" hint="What it does and when to use it. Luna decides from this sentence whether to read the rest." error={description}>
        {(p) => <textarea {...p} rows={3} maxLength={1024} placeholder="Checks an invoice file before a late-payment analysis. Use when a file has one row per invoice." value={form.description} onChange={(e) => set({ description: e.target.value })} />}
      </Field>
      <Field label="Instructions" hint="In Markdown. Numbered steps, what people often get wrong, and an example work best." error={wrong}>
        {(p) => <textarea {...p} className="skill-edit" rows={18} spellCheck={false} value={form.instructions} onChange={(e) => set({ instructions: e.target.value })} />}
      </Field>
      {Boolean(error) && !name && !description && !wrong && <ErrorNote error={error} />}
      {Object.values(other).map((message) => <p key={message} className="field-error">{message}</p>)}
      <div className="actions">
        <button type="submit" className="btn primary" disabled={!ready || busy}>{action}</button>
        <button type="button" className="btn quiet" onClick={onCancel}>Cancel</button>
        {example && empty && <button type="button" className="btn" onClick={() => setForm(splitSkill(example))}>Start from an example</button>}
      </div>
    </form>
  )
}

function Existing({ id }: { id: string }) {
  const skill = useQuery(queries.skill(id))
  return <Load query={skill} rows={8}>{(s) => <Detail skill={s} />}</Load>
}

function Detail({ skill: s }: { skill: SkillDetail }) {
  const { role, policy } = useSession()
  const client = useQueryClient()
  const navigate = useNavigate()
  const [mode, setMode] = useState<'read' | 'edit' | 'import' | 'delete'>('read')
  const manage = canAdminister(role) && !s.plugin
  const path = { params: { path: { skill_id: s.id } } }
  const keep = async (now: SkillDetail) => { client.setQueryData(queries.skill(s.id).queryKey, now); await client.invalidateQueries({ queryKey: queries.skills().queryKey, exact: true }) }
  const turn = useMutation({ mutationFn: () => call(api.PUT('/api/v1/skills/{skill_id}/enabled', { ...path, body: { enabled: !s.enabled, expected_revision: s.revision } })), onSuccess: keep })
  const edit = useMutation({
    mutationFn: (body: SkillText) => call(api.PUT('/api/v1/skills/{skill_id}', { ...path, body: { ...body, expected_revision: s.revision } })),
    onSuccess: async (now) => { await keep(now); setMode('read') },
  })
  const remove = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/skills/{skill_id}', { params: { path: { skill_id: s.id }, query: { expected_revision: s.revision } } })),
    onSuccess: async () => { void navigate('/skills', { replace: true }); await client.invalidateQueries({ queryKey: queries.skills().queryKey, exact: true }) },
  })
  if (mode === 'edit') {
    return (
      <>
        <PageHead title={`Edit ${s.name}`} lead={`Saving makes version ${s.version + 1}. Runs planned earlier keep saying which version they were given.`} />
        <SkillForm initial={{ name: s.name, description: s.description, instructions: s.instructions }} action="Save" error={edit.error} busy={edit.isPending} onSubmit={edit.mutate} onCancel={() => { edit.reset(); setMode('read') }} />
      </>
    )
  }
  const files = Object.entries(s.files)
  return (
    <>
      <title>{`${s.name} · Skills · DataFlowAI`}</title>
      <PageHead title={s.name} lead={s.description}>
        <a className="btn quiet" href={`/api/v1/skills/${s.id}/export`} download><Icon name="download" size={16} />Export</a>
        {manage && <>
          <button type="button" className="btn" disabled={turn.isPending} onClick={() => turn.mutate()}>{s.enabled ? 'Turn off' : 'Turn on'}</button>
          <button type="button" className="btn primary" onClick={() => { edit.reset(); setMode('edit') }}>Edit</button>
        </>}
      </PageHead>
      <p className="skill-state"><Status label={s.enabled ? ON : OFF} /> <span className="muted">Version {s.version}, saved {when(s.updated_at)} by {s.edited_by}</span></p>
      {turn.isError && <ErrorNote error={turn.error} />}
      {s.plugin && <Note action={<Link className="btn small" to="/plugins">Open plugins</Link>}>This skill came with the plugin {s.plugin}, and is changed or turned off there.</Note>}
      {!s.plugin && !manage && <p className="hint">Your admin sets up skills. You can choose this one when you start a run.</p>}
      {!policy.allow_external_provider && <SkillReach external={false} />}
      {manage && s.hints.length > 0 && <Note icon="info"><strong>Ideas to make it work better</strong><ul className="skill-problems">{s.hints.map((h) => <li key={h}>{h}</li>)}</ul></Note>}
      <section className="section"><header><h2>Instructions</h2></header><pre className="skill-text" tabIndex={0} aria-label="Instructions">{s.instructions}</pre></section>
      {files.length > 0 && (
        <section className="section"><header><h2>Files</h2><p className="hint">Luna opens these only when the instructions point to them.</p></header>
          {files.map(([name, content]) => <details key={name} className="more"><summary>{name}</summary><pre className="skill-text" tabIndex={0} aria-label={name}>{content}</pre></details>)}
        </section>
      )}
      {s.allowed_tools && <p className="hint">This skill lists allowed tools ({s.allowed_tools}). That is kept for other programs that read it, and gives Luna no extra permission.</p>}
      <section className="section"><header><h2>Versions</h2></header>
        <ul className="rows">{s.versions.map((v) => <li key={v.number}><span className="grow">Version {v.number}{v.number === s.version && ', in use'}</span><span className="sub">{when(v.created_at)}, {v.created_by}</span></li>)}</ul>
      </section>
      {manage && <div className="actions skill-end">
        <button type="button" className="btn" onClick={() => setMode('import')}><Icon name="upload" size={16} />Upload a new version</button>
        <button type="button" className="btn quiet danger" onClick={() => { remove.reset(); setMode('delete') }}>Delete</button>
      </div>}
      {mode === 'import' && <ImportDialog replaces={s} onClose={() => setMode('read')} />}
      {mode === 'delete' && (
        <Dialog title={`Delete ${s.name}?`} onClose={() => setMode('read')}>
          <p>Luna stops using it, and all its versions are deleted. Export it first if you may want it back.</p>
          {remove.isError && <ErrorNote error={remove.error} />}
          <div className="actions">
            <button type="button" className="btn danger primary" disabled={remove.isPending} onClick={() => remove.mutate()}>Delete</button>
            <button type="button" className="btn quiet" onClick={() => setMode('read')}>Keep it</button>
          </div>
        </Dialog>
      )}
    </>
  )
}
