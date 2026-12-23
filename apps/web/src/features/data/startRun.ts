import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router'
import { api, call } from '../../api/client'
import type { RunCreate } from '../../api/types'

/** Start a run and open it. The request key makes a repeated click or a retry return the same run. */
export function useStartRun() {
  const navigate = useNavigate()
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: RunCreate & { request_key: string }) => call(api.POST('/api/v1/runs', { body })),
    onSuccess: (run) => {
      void client.invalidateQueries({ queryKey: ['runs'] })
      void client.invalidateQueries({ queryKey: ['projects'] })
      void navigate(`/runs/${run.id}`)
    },
  })
}
