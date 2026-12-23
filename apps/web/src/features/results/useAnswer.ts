import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { api, call } from '../../api/client'
import { queries } from '../../api/queries'
import type { Exploration, Question } from '../../api/types'

export type Correction = NonNullable<Parameters<typeof correct>[1]>
const correct = (runId: string, body: { row_meaning?: string | null; columns?: Record<string, { label?: string | null; use?: 'add_up' | 'average' | 'group' | 'ignore' | null; unit?: string | null } | null> }) =>
  call(api.PUT('/api/v1/runs/{run_id}/meanings', { params: { path: { run_id: runId } }, body }))

export const isOpen = (e: Exploration | undefined) => e?.status === 'queued' || e?.status === 'running'

/** Sends one question, or a correction, to the server and follows it until there is an answer. */
export function useAnswer(runId: string, onDone?: () => void) {
  const client = useQueryClient()
  const send = useMutation({
    mutationFn: (what: { question: Question | null } | { correction: Correction }) => 'correction' in what ? correct(runId, what.correction)
      : call(api.POST('/api/v1/runs/{run_id}/explorations', { params: { path: { run_id: runId } }, body: { question: what.question } })),
    onSuccess: (asked) => client.setQueryData(queries.exploration(asked.id).queryKey, asked),
  })
  const id = send.data?.id
  const answer = useQuery({ ...queries.exploration(id ?? ''), enabled: Boolean(id) })
  const settled = id && answer.data && !isOpen(answer.data) ? `${id} ${send.submittedAt}` : null
  const findings = answer.data?.kind === 'findings' && answer.data.status === 'done'
  useEffect(() => {
    if (!settled) return
    if (findings) {
      void client.invalidateQueries({ queryKey: ['run', runId, 'insights'] })
      void client.invalidateQueries({ queryKey: ['dashboard'] })
    }
    if (answer.data?.status === 'done') onDone?.() // a failure keeps the form open, so its reason can be read
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once for each answer, whatever the caller passes
  }, [settled])
  return { send: send.mutate, answer: id ? answer.data : undefined, busy: send.isPending || (Boolean(id) && isOpen(answer.data)), error: send.error ?? answer.error }
}
