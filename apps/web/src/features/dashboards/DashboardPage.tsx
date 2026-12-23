import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import type { Dashboard, Tile } from '../../api/types'
import { useSession } from '../../app/session'
import { calendarDay } from '../../components/format'
import { Icon } from '../../components/Icon'
import { Dialog, Empty, ErrorNote, Field, Load, Note, PageHead, Segmented } from '../../components/ui'
import { canEdit } from '../../components/words'
import { ChartCard } from '../results/Chart'
import '../results/results.css'
import './dashboards.css'
import { draftOf, moved, requestOf, type Draft, type TileDraft } from './layout'

export function DashboardPage() {
  const { dashboardId = '' } = useParams()
  const board = useQuery(queries.dashboard(dashboardId))
  return (
    <div className="page results">
      <Load query={board}>{(data) => <Board board={data} />}</Load>
    </div>
  )
}

/** Where the figures come from. The date is when the file was uploaded, so nobody mistakes old figures for new ones. */
export function DataDate({ tile }: { tile: Tile }) {
  if (!tile.received_at) return null
  return <p className="hint data-date"><Icon name="clock" size={14} />Data of {calendarDay(tile.received_at)} from {tile.dataset_name}, version {tile.dataset_version}</p>
}

function Board({ board }: { board: Dashboard }) {
  const client = useQueryClient()
  const navigate = useNavigate()
  const edit = canEdit(useSession().role)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [deleting, setDeleting] = useState(false)
  const path = { params: { path: { dashboard_id: board.id } } }
  const keep = (next: Dashboard) => { client.setQueryData(queries.dashboard(board.id).queryKey, next); void client.invalidateQueries({ queryKey: ['dashboards'] }) }
  const save = useMutation({ mutationFn: (d: Draft) => call(api.PUT('/api/v1/dashboards/{dashboard_id}', { ...path, body: requestOf(d) })), onSuccess: (next) => { keep(next); setDraft(null) } })
  const refresh = useMutation({ mutationFn: () => call(api.POST('/api/v1/dashboards/{dashboard_id}/refresh', path)), onSuccess: keep })
  const remove = useMutation({
    mutationFn: () => call(api.DELETE('/api/v1/dashboards/{dashboard_id}', path)),
    onSuccess: () => { void client.invalidateQueries({ queryKey: ['dashboards'] }); void navigate('/dashboards') },
  })
  const failed = board.tiles.some((t) => t.status === 'failed')
  const tiles = draft ? draft.tiles.flatMap((d) => board.tiles.filter((t) => t.id === d.id).map((t) => ({ ...t, width: d.width, draft: d }))) : board.tiles.map((t) => ({ ...t, draft: null }))
  const change = (patch: Partial<Draft>) => { if (draft) setDraft({ ...draft, ...patch }) }
  const changeTile = (id: string, patch: Partial<TileDraft>) => change({ tiles: draft?.tiles.map((t) => (t.id === id ? { ...t, ...patch } : t)) })
  return (
    <>
      <title>{`${board.name} · DataFlowAI`}</title>
      <PageHead title={draft ? 'Edit dashboard' : board.name} lead={draft ? undefined : `In ${board.project_name}. Every chart is worked out again when a new run of its data finishes.`}>
        {draft ? <>
          <button type="button" className="btn primary" disabled={save.isPending || !draft.name.trim()} onClick={() => save.mutate(draft)}>Save</button>
          <button type="button" className="btn" onClick={() => { setDraft(null); save.reset() }}>Cancel</button>
          <button type="button" className="btn danger" onClick={() => setDeleting(true)}><Icon name="trash" size={16} />Delete</button>
        </> : <>
          {edit && failed && <button type="button" className="btn" disabled={refresh.isPending} onClick={() => refresh.mutate()}><Icon name="refresh" size={16} />Try failed charts again</button>}
          {board.tiles.length > 0 && <Link className="btn" to={`/dashboards/${board.id}/report`}><Icon name="print" size={16} />Report</Link>}
          {edit && <button type="button" className="btn" onClick={() => { save.reset(); setDraft(draftOf(board)) }}>Edit</button>}
        </>}
      </PageHead>
      {save.isError && <ErrorNote title="The changes were not saved." error={save.error} />}
      {refresh.isError && <ErrorNote error={refresh.error} />}
      {draft && <div className="board-name"><Field label="Name">{(p) => <input {...p} maxLength={120} value={draft.name} onChange={(e) => change({ name: e.target.value })} />}</Field></div>}
      {tiles.length === 0 && <Empty icon="chart" title={draft ? 'All charts are taken off' : 'No charts yet'}>{draft ? 'Save to keep it this way, or cancel to bring them back.' : edit ? 'Open the findings of a run in this project and choose “Dashboard” under a chart.' : 'An analyst can add charts from the findings of a run.'}</Empty>}
      <div className="chart-grid board">
        {tiles.map((t, i) => (
          <div key={t.id} className={t.width === 'full' ? 'board-tile full' : 'board-tile'}>
            {t.draft ? <TileEditor tile={t} draft={t.draft} first={i === 0} last={i === tiles.length - 1} onChange={(patch) => changeTile(t.id, patch)}
              onMove={(by) => change({ tiles: moved(draft!.tiles, i, by) })} onRemove={() => change({ tiles: draft!.tiles.filter((x) => x.id !== t.id) })} /> : <TileCard tile={t} />}
          </div>
        ))}
      </div>
      {deleting && (
        <Dialog title="Delete this dashboard?" onClose={() => setDeleting(false)}>
          <p>{board.name} is removed for everyone. The runs and their findings stay.</p>
          {remove.isError && <ErrorNote error={remove.error} />}
          <div className="actions"><button type="button" className="btn danger primary" disabled={remove.isPending} onClick={() => remove.mutate()}>Delete</button><button type="button" className="btn" onClick={() => setDeleting(false)}>Keep it</button></div>
        </Dialog>
      )}
    </>
  )
}

export function TileCard({ tile, printed }: { tile: Tile; printed?: boolean }) {
  const state = tile.status === 'updating' ? <Note tone="active" icon="ring">{tile.chart ? 'Newer data has arrived. This chart is being updated.' : 'Working this out.'}</Note>
    : tile.status === 'failed' ? <Note tone="attention" icon="alert">{tile.chart ? 'This could not be worked out on the newest data, so the last good figures are shown. ' : ''}{tile.problem}</Note> : null
  if (!tile.chart) return <article className="chart-card"><h3>{tile.heading ?? 'This chart has no figures yet'}</h3>{state}</article>
  return (
    <ChartCard chart={tile.chart} heading={tile.heading} printed={printed} about={<><DataDate tile={tile} />{state}</>}>
      {tile.run_id && <Link className="btn quiet small" to={`/runs/${tile.run_id}/insights`}>Open the run</Link>}
    </ChartCard>
  )
}

function TileEditor({ tile, draft, first, last, onChange, onMove, onRemove }: {
  tile: Tile; draft: TileDraft; first: boolean; last: boolean; onChange: (patch: Partial<TileDraft>) => void; onMove: (by: -1 | 1) => void; onRemove: () => void
}) {
  const name = draft.heading || tile.chart?.title || 'this chart'
  return (
    <article className="chart-card">
      <h3>{tile.chart?.title ?? 'A chart without figures'}</h3>
      <Field label="Your own heading" optional hint="Leave it empty to show the sentence above, which stays up to date.">{(p) => <input {...p} maxLength={160} value={draft.heading} onChange={(e) => onChange({ heading: e.target.value })} />}</Field>
      <Segmented name={`width-${tile.id}`} legend="Width" value={draft.width} options={[{ value: 'half', label: 'Half' }, { value: 'full', label: 'Full' }]} onChange={(width) => onChange({ width })} />
      <div className="actions">
        <button type="button" className="btn small" disabled={first} aria-label={`Move “${name}” earlier`} onClick={() => onMove(-1)}><span className="flip"><Icon name="down" size={15} /></span>Earlier</button>
        <button type="button" className="btn small" disabled={last} aria-label={`Move “${name}” later`} onClick={() => onMove(1)}><Icon name="down" size={15} />Later</button>
        <button type="button" className="btn small danger" aria-label={`Take “${name}” off`} onClick={onRemove}><Icon name="trash" size={15} />Take off</button>
      </div>
    </article>
  )
}
