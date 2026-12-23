import type { Role } from '../../api/types'

export interface Access { can_access_raw: boolean; can_download_models: boolean }

/** Where an invitation starts. An admin can change either permission before and after. */
export const USUAL_ACCESS: Record<Role, Access> = {
  viewer: { can_access_raw: false, can_download_models: false },
  analyst: { can_access_raw: true, can_download_models: true },
  reviewer: { can_access_raw: true, can_download_models: false },
  developer: { can_access_raw: true, can_download_models: true },
  admin: { can_access_raw: true, can_download_models: true },
}

/** The token follows the #, which browsers keep to themselves, so it reaches no server log. */
export const joinLink = (origin: string, token: string) => `${origin}/join#${token}`

export function accessWords({ can_access_raw: raw, can_download_models: models }: Access): string {
  if (raw && models) return 'Raw data and model downloads'
  return raw ? 'Raw data, no model downloads' : models ? 'Model downloads, no raw data' : 'No raw data or model downloads'
}
