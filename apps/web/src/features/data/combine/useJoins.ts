import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { queries } from '../../../api/queries'
import type { DatasetVersion } from '../../../api/types'

/** Combined files of a project. A file becoming ready can make one outdated, and a finished build adds a file. */
export function useJoins(projectId: string, versions: DatasetVersion[] | undefined) {
  const client = useQueryClient()
  const { data } = useQuery(queries.joins(projectId))
  const files = versions?.map((v) => `${v.id} ${v.status}`).join()
  const building = data?.building.filter((b) => b.status === 'queued').length
  useEffect(() => { if (files !== undefined) void client.invalidateQueries({ queryKey: queries.joins(projectId).queryKey }) }, [client, projectId, files])
  useEffect(() => { if (building !== undefined) void client.invalidateQueries({ queryKey: queries.datasets(projectId).queryKey }) }, [client, projectId, building])
  return data
}
