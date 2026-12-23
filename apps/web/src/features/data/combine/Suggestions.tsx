import { useQuery } from '@tanstack/react-query'
import { queries } from '../../../api/queries'
import type { DatasetVersion } from '../../../api/types'
import { ErrorNote, Note, Status } from '../../../components/ui'
import { fromRecipe, fromSuggestion, keyText, type Draft } from './recipe'

/** Files that belong together, found by comparing names and values. Says so when nothing fits. */
export function Suggestions({ projectId, files, onUse }: { projectId: string; files: DatasetVersion[]; onUse: (draft: Draft) => void }) {
  const asked = useQuery(queries.joinSuggestions(projectId, files.map((f) => f.id)))
  const job = useQuery({ ...queries.joinJob(asked.data?.id ?? ''), enabled: asked.isSuccess })
  const name = (id: string) => files.find((f) => f.id === id)?.dataset_name ?? 'a file'
  const known = (ids: string[]) => ids.every((id) => files.some((f) => f.id === id))
  if (asked.isError) return <p className="hint">No suggestions. {asked.error.message}</p>
  if (job.isError) return <ErrorNote title="Suggestions could not be read." error={job.error} retry={() => void job.refetch()} />
  if (!job.data || job.data.status === 'queued') return <Status label={{ word: 'Looking for columns that match', tone: 'active', icon: 'ring' }} />
  const found = job.data.suggestions
  if (job.data.status === 'failed' || !found) return <Note tone="attention" icon="alert">Suggestions are not available. {job.data.error_message} You can still choose the files yourself.</Note>
  const all = found.combined
  const usable = found.suggestions.filter((s) => known([s.left, s.right]))
  const alone = (found.unconnected ?? []).filter((id) => known([id])).map(name)
  const skipped = Object.entries(found.skipped ?? {}).filter(([id]) => known([id]))
  return (
    <section className="stack">
      {usable.length === 0
        ? <Note>No columns in these files clearly belong together, so nothing is suggested. If you know which columns match, choose them below.</Note>
        : <h3>Suggested</h3>}
      {all && known([all.base, ...all.steps.map((s) => s.dataset_version_id)]) && (
        <article className="cmb-card">
          <div><h4>All {all.steps.length + 1} connected files</h4><p className="hint wrap">{[all.base, ...all.steps.map((s) => s.dataset_version_id)].map(name).join(', ')}</p></div>
          <button type="button" className="btn small" onClick={() => onUse(fromRecipe(all))}>Use this</button>
        </article>
      )}
      {usable.map((s) => (
        <article className="cmb-card" key={`${s.left} ${s.right}`}>
          <div>
            <h4 className="wrap">{name(s.left)} with {name(s.right)}</h4>
            <p className="hint wrap">Matched on {keyText(s.keys)}</p>
            <ul className="cmb-list">{s.reasons.map((r) => <li key={r} className="wrap">{r}</li>)}</ul>
          </div>
          <button type="button" className="btn small" onClick={() => onUse(fromSuggestion(s))}>Use this</button>
        </article>
      ))}
      {usable.length > 0 && alone.length > 0 && <p className="hint wrap">No match was found for {alone.join(', ')}.</p>}
      {skipped.map(([id, why]) => <p key={id} className="hint wrap">{name(id)} was not checked. {why}</p>)}
    </section>
  )
}
