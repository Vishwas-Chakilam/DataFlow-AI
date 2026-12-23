import { describe, expect, it } from 'vitest'
import type { Dashboard } from '../../api/types'
import { draftOf, moved, requestOf } from './layout'

describe('dashboard layout', () => {
  it('moves one step and stops at the ends', () => {
    expect(moved(['a', 'b', 'c'], 1, -1)).toEqual(['b', 'a', 'c'])
    expect(moved(['a', 'b', 'c'], 1, 1)).toEqual(['a', 'c', 'b'])
    const same = ['a', 'b']
    expect(moved(same, 0, -1)).toBe(same)
    expect(moved(same, 1, 1)).toBe(same)
  })
  it('sends the order on screen, and no heading rather than an empty one', () => {
    const board = { revision: 4, name: 'Sales', tiles: [{ id: '1', width: 'half', heading: null }, { id: '2', width: 'full', heading: 'Mine' }] } as Dashboard
    const draft = draftOf(board)
    expect(requestOf({ ...draft, name: ' Sales ', tiles: moved(draft.tiles, 0, 1) })).toEqual({
      name: 'Sales', expected_revision: 4, tiles: [{ id: '2', width: 'full', heading: 'Mine' }, { id: '1', width: 'half', heading: null }],
    })
  })
  it('keeps the revision editing started from', () => {
    const draft = draftOf({ revision: 4, name: 'Sales', tiles: [] as Dashboard['tiles'] } as Dashboard)
    expect(requestOf({ ...draft, name: 'Mine' }).expected_revision).toBe(4)
  })
})
