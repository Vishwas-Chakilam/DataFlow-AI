import { useQuery } from '@tanstack/react-query'
import { createContext, useContext } from 'react'
import { queries } from '../api/queries'
import type { Session } from '../api/types'

export const SessionContext = createContext<Session | null>(null)

/** The signed-in person. Only used below the shell, which renders nothing else without a session. */
export function useSession(): Session {
  const session = useContext(SessionContext)
  if (!session) throw new Error('useSession needs a signed-in page')
  return session
}

const KEY = 'dataflowai.project'

export function rememberProject(id: string) {
  try { localStorage.setItem(KEY, id) } catch { /* storage can be turned off; the first project is used instead */ }
}

/** The project last worked in, if it still exists, or the newest one. */
export function useCurrentProject(fromPage?: string) {
  const { data: projects } = useQuery(queries.projects())
  let last: string | null = null
  try { last = localStorage.getItem(KEY) } catch { /* same as above */ }
  return projects?.find((p) => p.id === fromPage) ?? projects?.find((p) => p.id === last) ?? projects?.[0]
}
