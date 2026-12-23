import { describe, expect, it } from 'vitest'
import type { Memory, MemoryDetail, MemoryStore } from '../../api/types'
import { fullness, origin, storeState, usage } from './words'

const memory = (given: Partial<Memory>) => ({ kind: 'outcome', author: null, from_conversation: false, runs: 2, last_seen: new Date().toISOString(), ...given }) as Memory
const store = (given: Partial<MemoryStore>) => ({ status: 'active', total: 10, to_send: 0, to_remove: 0, ...given }) as MemoryStore

describe('memories in words', () => {
  it('says who or what a memory comes from', () => {
    expect(origin(memory({}))).toMatch(/^Learned from 2 runs, last /)
    expect(origin(memory({ author: 'Ana' }))).toMatch(/Corrected by Ana$/)
    expect(origin(memory({ kind: 'note', author: 'Ana' }))).toMatch(/^Written by Ana/)
    expect(origin(memory({ kind: 'note', from_conversation: true }))).toMatch(/^Noted by Luna in a conversation/)
  })
  it('warns before memories are dropped to make room', () => {
    const limits = { project_limit: 200, organization_limit: 2000, organization_total: 300 }
    expect(fullness(179, limits)).toBeNull()
    expect(fullness(180, limits)).toMatch(/^This project has 180 of at most 200 memories\. .*Notes and corrected memories go last/)
    expect(fullness(3, { ...limits, organization_total: 1900 })).toMatch(/^Your organization has 1,900 of at most 2,000/)
  })
  it('says where a memory was used without promising plans for a note', () => {
    const plan = (used: boolean) => ({ used }) as MemoryDetail['used_in'][number]
    const used = (given: Partial<MemoryDetail>) => usage({ kind: 'outcome', was: null, used_in: [], conversations: 0, ...given })
    expect(used({ kind: 'note', conversations: 1 })).toBe('Notes are not used in plans. Luna finds them when it answers questions. Luna was given it in 1 conversation.')
    expect(used({})).toBe('No plan has used it so far.')
    expect(used({ used_in: [plan(false)] })).toBe('Luna looked at it for 1 plan without using it.')
    expect(used({ used_in: [plan(true), plan(false)] })).toBe('Luna also looked at it for 1 other plan without using it.')
    expect(used({ was: 'Old', used_in: [plan(true)] })).toMatch(/^Plans do not use a fact/)
  })
  it('shows progress while a store is filled and what is still held after a deletion', () => {
    expect(storeState(store({ status: 'indexing', to_send: 4 }))).toMatchObject({ done: 6, total: 10 })
    expect(storeState(store({})).word).toBe('In use and up to date.')
    expect(storeState(store({ to_remove: 1, to_send: 2 })).word).toBe('In use, 2 memories still to send, 1 deleted memory not yet removed there.')
  })
})
