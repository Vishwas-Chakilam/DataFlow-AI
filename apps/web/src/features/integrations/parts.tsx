import { useInfiniteQuery } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { Dialog, ErrorNote, Skeleton } from '../../components/ui'

/** Asks before something is removed for good. */
export function ConfirmDialog({ title, action, keep = 'Keep it', error, busy, onConfirm, onClose, children }: {
  title: string; action: string; keep?: string; error: unknown; busy: boolean; onConfirm: () => void; onClose: () => void; children: ReactNode
}) {
  return (
    <Dialog title={title} onClose={onClose}>
      <p>{children}</p>
      {Boolean(error) && <ErrorNote error={error} />}
      <div className="actions">
        <button type="button" className="btn danger primary" disabled={busy} onClick={onConfirm}>{action}</button>
        <button type="button" className="btn quiet" onClick={onClose}>{keep}</button>
      </div>
    </Dialog>
  )
}

const PAGE = 50

/** Newest first, with earlier entries on request. */
export function HistoryDialog<T extends { id: string; seq: number }>({ title, name, empty, load, row, onClose }: {
  title: string; name: string[]; empty: string; load: (page: { before?: number; limit: number }) => Promise<T[]>; row: (entry: T) => ReactNode; onClose: () => void
}) {
  const history = useInfiniteQuery({
    queryKey: [...name, 'history'],
    initialPageParam: undefined as number | undefined,
    queryFn: ({ pageParam }) => load({ limit: PAGE, ...(pageParam !== undefined && { before: pageParam }) }),
    getNextPageParam: (last) => (last.length === PAGE ? last[last.length - 1]?.seq : undefined),
  })
  const entries = history.data?.pages.flat() ?? []
  return (
    <Dialog sheet title={title} onClose={onClose}>
      {history.isPending && <Skeleton rows={4} />}
      {history.isError && <ErrorNote error={history.error} retry={() => void history.refetch()} />}
      {history.data && (entries.length === 0 ? <p className="muted">{empty}</p> : <ul className="rows in-rows">{entries.map((e) => <li key={e.id}>{row(e)}</li>)}</ul>)}
      {history.hasNextPage && <button type="button" className="btn small" disabled={history.isFetchingNextPage} onClick={() => void history.fetchNextPage()}>Show earlier</button>}
    </Dialog>
  )
}
