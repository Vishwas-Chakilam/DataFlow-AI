import { useMutation, useQueryClient } from '@tanstack/react-query'
import { api, call, newId } from '../../api/client'
import { ApiError } from '../../api/errors'
import { queries } from '../../api/queries'
import type { Command, Run } from '../../api/types'

export interface SendCommand { send: (action: Command, nodeId?: string) => void; isPending: boolean; error: unknown; action: Command | undefined; clear: () => void }

/** Ask the run to do something. The ID stays the same across retries, so a lost answer cannot apply it twice. */
export function useCommand(run: Run): SendCommand {
  const client = useQueryClient()
  const refresh = () => client.invalidateQueries({ queryKey: queries.run(run.id).queryKey, exact: true })
  const mutation = useMutation({
    mutationFn: (body: { command_id: string; action: Command; expected_revision: number; node_id: string | null }) =>
      call(api.POST('/api/v1/runs/{run_id}/commands', { params: { path: { run_id: run.id } }, body })),
    retry: (failures, error) => failures < 3 && error instanceof ApiError && (error.status === 0 || error.status >= 500),
    onSettled: refresh,
  })
  return {
    send: (action, nodeId) => mutation.mutate({ command_id: newId(), action, expected_revision: run.revision, node_id: nodeId ?? null }),
    isPending: mutation.isPending, error: mutation.error, action: mutation.variables?.action, clear: mutation.reset,
  }
}
