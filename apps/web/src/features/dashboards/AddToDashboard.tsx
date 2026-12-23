import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import type { ChartSpec, Question, Run } from '../../api/types'
import { useSession } from '../../app/session'
import { Icon } from '../../components/Icon'
import { Dialog, ErrorNote, Field, Load, Note } from '../../components/ui'
import { canEdit } from '../../components/words'

/** Keeps a chart's question on a dashboard. A chart without a question to repeat, such as a comparison of two runs, has no button. */
export function AddToDashboard({ chart, run }: { chart: ChartSpec; run: Run }) {
  const [open, setOpen] = useState(false)
  const { role } = useSession()
  if (!chart.ask || !canEdit(role)) return null
  return (
    <>
      <button type="button" className="btn small" aria-label={`Add “${chart.title}” to a dashboard`} onClick={() => setOpen(true)}><Icon name="plus" size={15} />Dashboard</button>
      {open && <AddDialog chart={chart} run={run} onClose={() => setOpen(false)} />}
    </>
  )
}

const NEW = 'new'

function AddDialog({ chart, run, onClose }: { chart: ChartSpec; run: Run; onClose: () => void }) {
  const client = useQueryClient()
  const dashboards = useQuery(queries.dashboards(run.project_id))
  const [picked, setPicked] = useState<string | null>(null)
  const [name, setName] = useState('')
  const target = picked ?? dashboards.data?.[0]?.id ?? NEW
  const add = useMutation({
    mutationFn: async () => {
      let id = target
      if (id === NEW) {
        id = (await call(api.POST('/api/v1/dashboards', { body: { project_id: run.project_id, name: name.trim() } }))).id
        setPicked(id) // if adding the chart fails, trying again must not make a second dashboard
      }
      return call(api.POST('/api/v1/dashboards/{dashboard_id}/tiles', { params: { path: { dashboard_id: id } }, body: { run_id: run.id, question: chart.ask as unknown as Question, width: 'half' } }))
    },
    onSuccess: (board) => client.setQueryData(queries.dashboard(board.id).queryKey, board),
    onSettled: () => client.invalidateQueries({ queryKey: ['dashboards'] }),
  })
  return (
    <Dialog title="Add to a dashboard" onClose={onClose}>
      <p>{chart.title}</p>
      {add.data ? (
        <>
          <Note tone="good" icon="done">Added to {add.data.name}. It is worked out again whenever a new run of this dataset finishes.</Note>
          <div className="actions"><Link className="btn primary" to={`/dashboards/${add.data.id}`}>Open the dashboard</Link><button type="button" className="btn" onClick={onClose}>Stay here</button></div>
        </>
      ) : (
        <Load query={dashboards} rows={2}>
          {(all) => (
            <form className="stack" onSubmit={(e) => { e.preventDefault(); add.mutate() }}>
              {all.length > 0 && (
                <Field label="Dashboard">
                  {(p) => <select {...p} value={target} onChange={(e) => setPicked(e.target.value)}>{all.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}<option value={NEW}>A new dashboard</option></select>}
                </Field>
              )}
              {target === NEW && <Field label="Name of the new dashboard">{(p) => <input {...p} maxLength={120} placeholder="Monthly sales" value={name} onChange={(e) => setName(e.target.value)} />}</Field>}
              {add.isError && <ErrorNote error={add.error} />}
              <div className="actions">
                <button type="submit" className="btn primary" disabled={add.isPending || (target === NEW && !name.trim())}>Add the chart</button>
                <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
              </div>
            </form>
          )}
        </Load>
      )}
    </Dialog>
  )
}
