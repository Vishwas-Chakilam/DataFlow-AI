import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import { useSession } from '../../app/session'
import { when } from '../../components/format'
import { Empty, ErrorNote, Load, PageHead } from '../../components/ui'
import { Table } from '../../components/Table'
import { canAudit } from '../../components/words'
import { actionWord, auditDetail, objectLink, objectWord } from './audit'
import './operations.css'

const PAGE = 50

export function AuditPage() {
  const { role } = useSession()
  return (
    <div className="page">
      <title>Audit log · DataFlowAI</title>
      {canAudit(role) ? <Audit /> : <Empty icon="lock" title="Your role cannot see the audit log">It records who did what. Reviewers, developers and admins can read it.</Empty>}
    </div>
  )
}

function Audit() {
  const { data: registry } = useQuery(queries.registry())
  const log = useInfiniteQuery({
    queryKey: ['audit'],
    queryFn: ({ pageParam }) => call(api.GET('/api/v1/audit', { params: { query: { limit: PAGE, before: pageParam } } })),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (last) => (last.length === PAGE ? last.at(-1)?.id : undefined),
  })
  const stageWord = (nodeId: string) => registry?.nodes.find((n) => n.kind === nodeId.replace(/_\d+$/, ''))?.title ?? nodeId
  return (
    <>
      <PageHead title="Audit log" lead="Who did what in your organization, newest first. Entries cannot be changed.">
        <button type="button" className="btn" disabled={log.isFetching} onClick={() => void log.refetch()}>Refresh</button>
      </PageHead>
      <Load query={log} rows={8}>
        {({ pages }) => (
          <Table caption="Audit log" rows={pages.flat()} rowKey={(e) => String(e.id)} empty="Nothing has been recorded yet." columns={[
            { key: 'action', label: 'What happened', render: (e) => actionWord(e.action) },
            { key: 'actor', label: 'Who', render: (e) => e.actor ?? <span className="muted">DataFlowAI</span> },
            { key: 'when', label: 'When', render: (e) => <span className="ops-when">{when(e.created_at)}</span> },
            { key: 'object', label: 'On', render: (e) => {
              const link = objectLink(e)
              const text = <>{objectWord(e.object_type)} <code title={e.object_id}>{e.object_id.slice(0, 8)}</code></>
              return <span className="ops-when">{link ? <Link to={link}>{text}</Link> : text}</span>
            } },
            { key: 'detail', label: 'Detail', render: (e) => auditDetail(e, stageWord) },
          ]} />
        )}
      </Load>
      {log.isFetchNextPageError && <ErrorNote error={log.error} />}
      {log.hasNextPage && <button type="button" className="btn ops-more" disabled={log.isFetchingNextPage} onClick={() => void log.fetchNextPage()}>{log.isFetchingNextPage ? 'Loading' : 'Load older'}</button>}
    </>
  )
}
