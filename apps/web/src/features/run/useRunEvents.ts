import { queryOptions, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useEffect, useReducer, useRef, useState } from 'react'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import type { Run, RunEvent } from '../../api/types'
import { announcement, applyEvent, nextLink, staleReads, type Connection } from './events'

const PAGES = 40
const SETTLE = 200
const RETRY = 3000

/** The whole history of a run. Later reads fetch only what is new. */
export const historyQuery = (runId: string, client: QueryClient) => queryOptions({
  queryKey: ['run', runId, 'events'],
  queryFn: async (): Promise<RunEvent[]> => {
    let events = client.getQueryData<RunEvent[]>(['run', runId, 'events']) ?? []
    for (let page = 0; page < PAGES; page += 1) {
      const after = events.at(-1)?.seq ?? 0
      const next = await call(api.GET('/api/v1/runs/{run_id}/events/page', { params: { path: { run_id: runId }, query: { after } } }))
      events = [...events, ...next.events]
      if (!next.events.length || (events.at(-1)?.seq ?? 0) >= next.last_seq) break
    }
    return events
  },
})

/**
 * Keeps the run on screen current. The server is the record: each event is applied at once so progress moves,
 * and the reads it affects are fetched again. A dropped stream continues after the last event seen.
 */
export function useRunEvents(runId: string, live: boolean, titleOf: (id: string) => string): { connection: Connection; spoken: string } {
  const client = useQueryClient()
  const [link, move] = useReducer(nextLink, { connection: 'connecting', failures: 0 })
  const [spoken, speak] = useState('')
  const name = useRef(titleOf) // names change with every read; the stream must not restart for that
  useEffect(() => { name.current = titleOf }, [titleOf])

  useEffect(() => {
    if (!live) return
    const key = queries.run(runId).queryKey
    const stale = new Set<string>()
    let source: EventSource | null = null
    let settle: ReturnType<typeof setTimeout> | undefined
    let retry: ReturnType<typeof setTimeout> | undefined
    let cursor = client.getQueryData<Run>(key)?.last_seq ?? 0

    const refresh = () => {
      settle = undefined
      for (const read of stale) void client.invalidateQueries({ queryKey: read === 'snapshot' ? key : [...key, read], exact: true })
      stale.clear()
    }
    const mark = (reads: string[]) => {
      reads.forEach((r) => stale.add(r))
      if (reads.length && settle === undefined) settle = setTimeout(refresh, SETTLE)
    }
    const open = () => {
      source = new EventSource(`/api/v1/runs/${runId}/events?after=${cursor}`)
      source.onopen = () => { move('open'); mark(['snapshot']) }
      source.onerror = () => {
        move('error')
        // The browser retries a dropped stream itself. A refused one stays closed, so it is opened again here.
        if (source?.readyState === EventSource.CLOSED) {
          clearTimeout(retry)
          retry = setTimeout(open, RETRY)
          void client.invalidateQueries({ queryKey: queries.session().queryKey })
        }
      }
      source.addEventListener('run', (message) => {
        const event = JSON.parse((message as MessageEvent<string>).data) as RunEvent
        cursor = Math.max(cursor, event.seq)
        const run = client.getQueryData<Run>(key)
        if (!run) return
        client.setQueryData<Run>(key, applyEvent(run, event))
        const reads = staleReads(run, event)
        mark(reads.length ? [...reads, 'events'] : reads)
        const words = announcement(event, name.current)
        if (words) speak(words)
      })
      source.addEventListener('reset', () => { cursor = 0; void client.resetQueries({ queryKey: [...key, 'events'] }); mark(['snapshot']) })
      source.addEventListener('signed_out', () => { source?.close(); move('signed_out'); client.setQueryData(queries.session().queryKey, null) })
      source.addEventListener('end', () => { source?.close(); move('end') })
    }
    open()
    return () => {
      source?.close()
      clearTimeout(settle)
      clearTimeout(retry)
      // The run ended, or the page was left: read everything once more so that nothing the stream skipped is missing.
      void client.invalidateQueries({ queryKey: key })
      void client.invalidateQueries({ queryKey: ['runs'] })
    }
  }, [client, runId, live])

  return { connection: live ? link.connection : 'ended', spoken }
}
