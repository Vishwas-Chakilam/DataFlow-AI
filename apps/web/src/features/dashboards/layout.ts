import type { Dashboard, Tile } from '../../api/types'

export interface TileDraft { id: string; width: Tile['width']; heading: string }
/** `revision` is the one editing started from, so a colleague's later change is noticed instead of overwritten. */
export interface Draft { revision: number; name: string; tiles: TileDraft[] }

export const draftOf = (board: Dashboard): Draft => ({ revision: board.revision, name: board.name, tiles: board.tiles.map((t) => ({ id: t.id, width: t.width, heading: t.heading ?? '' })) })

/** Moves one item a step earlier (-1) or later (1). At either end nothing changes. */
export function moved<T>(items: T[], index: number, by: -1 | 1): T[] {
  const to = index + by
  if (to < 0 || to >= items.length) return items
  const next = [...items]
  ;[next[index], next[to]] = [next[to]!, next[index]!]
  return next
}

export const requestOf = (draft: Draft) => ({
  name: draft.name.trim(), expected_revision: draft.revision, tiles: draft.tiles.map((t) => ({ id: t.id, width: t.width, heading: t.heading.trim() || null })),
})
