import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router'
import { api, call } from '../../api/client'
import { fieldErrors } from '../../api/errors'
import type { SkillDetail } from '../../api/types'
import { Dialog, ErrorNote, Field, Segmented } from '../../components/ui'
import { readSkillFile } from './skill'

/** Adds a skill from a SKILL.md or a zipped skill folder, or saves it as the next version of `replaces`. */
export function ImportDialog({ replaces, onClose }: { replaces?: SkillDetail; onClose: () => void }) {
  const client = useQueryClient()
  const navigate = useNavigate()
  const [from, setFrom] = useState<'file' | 'text'>('file')
  const [file, setFile] = useState<File | null>(null)
  const [text, setText] = useState('')
  const add = useMutation({
    mutationFn: async () => {
      const source = from === 'text' ? { skill_md: text } : await readSkillFile(file!)
      return call(api.POST('/api/v1/skills/import', { body: { ...source, replaces: replaces?.id, expected_revision: replaces?.revision } }))
    },
    onSuccess: async (skill) => { await client.invalidateQueries({ queryKey: ['skills'] }); onClose(); void navigate(`/skills/${skill.id}`) },
  })
  const ready = from === 'text' ? Boolean(text.trim()) : Boolean(file)
  const problems = Object.values(fieldErrors(add.error))
  return (
    <Dialog title={replaces ? `New version of ${replaces.name}` : 'Import a skill'} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (ready) add.mutate() }}>
        <p className="muted">In the open Agent Skills format: one SKILL.md, or a zip of one skill folder with text files in references and assets. Scripts are refused, and links are never opened.</p>
        <Segmented name="from" legend="Import from" hideLegend value={from} onChange={(value) => { setFrom(value); add.reset() }} options={[{ value: 'file', label: 'A file' }, { value: 'text', label: 'Pasted text' }]} />
        {from === 'file' ? (
          <Field label="SKILL.md or zip">{(p) => <input {...p} type="file" accept=".md,.zip" onChange={(e) => { setFile(e.target.files?.[0] ?? null); add.reset() }} />}</Field>
        ) : (
          <Field label="SKILL.md">{(p) => <textarea {...p} className="skill-edit" rows={10} spellCheck={false} placeholder={'---\nname: invoice-review\ndescription: Checks an invoice file. Use when…\n---\n\n## Steps'} value={text} onChange={(e) => { setText(e.target.value); add.reset() }} />}</Field>
        )}
        {add.isError && <ErrorNote error={add.error} />}
        {problems.length > 1 && <ul className="skill-problems">{problems.map((p) => <li key={p}>{p}</li>)}</ul>}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!ready || add.isPending}>{replaces ? 'Save as the next version' : 'Import'}</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}
