import { useQuery } from '@tanstack/react-query'
import { useEffect } from 'react'
import { Link } from 'react-router'
import { queries } from '../../api/queries'
import { useSession } from '../../app/session'
import { plural } from '../../components/format'
import { ErrorNote } from '../../components/ui'
import { stillOn } from './form'

/** Which of the organization's skills Luna may read for this run. Untouched, it is every one that is on. */
export function SkillPicker({ chosen, onChange }: { chosen: string[] | null; onChange: (chosen: string[] | null) => void }) {
  const { policy } = useSession()
  const { data, isError, error, refetch } = useQuery(queries.skills())
  const on = data?.items.filter((s) => s.enabled) ?? []
  const kept = data && stillOn(chosen, on.map((s) => s.id))
  const gone = kept ? chosen!.length - kept.length : 0
  useEffect(() => { if (kept && gone > 0) onChange(kept) }) // a repeated run may name a skill that was switched off since
  if (isError && !data) return <ErrorNote error={error} retry={() => void refetch()} />
  if (on.length === 0) return null
  const picked = on.filter((s) => chosen === null || chosen.includes(s.id)).map((s) => s.id)
  const toggle = (id: string, use: boolean) => {
    const next = on.map((s) => s.id).filter((s) => (s === id ? use : picked.includes(s)))
    onChange(next.length === on.length ? null : next)
  }
  return (
    <details>
      <summary>Your organization’s skills: {picked.length === on.length ? `all ${on.length}` : `${picked.length} of ${on.length}`}</summary>
      <fieldset className="stack">
        <legend className="sr-only">Skills Luna may use for this run</legend>
        <p className="hint">{policy.allow_external_provider ? `Luna reads the ones that fit the data. ${plural(picked.length, 'skill')} may be sent to the outside planning model.` : 'Your organization does not allow an outside planning model, and the built-in rules cannot read skills, so this has no effect now.'} <Link to="/skills">See all skills</Link></p>
        {on.map((s) => (
          <label key={s.id} className="check-row skill-pick"><input type="checkbox" checked={picked.includes(s.id)} onChange={(e) => toggle(s.id, e.target.checked)} /><span><strong>{s.name}</strong> <span className="muted">{s.description}</span></span></label>
        ))}
      </fieldset>
    </details>
  )
}
