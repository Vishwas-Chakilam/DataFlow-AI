import { expect, it } from 'vitest'
import { bodyOf, draftOf, modelState, needsTest, type ModelPage } from './model'

const provider = (name: 'anthropic' | 'compatible', address: string | null) => ({ provider: name, label: name, address, example: null, needs_key: address !== null, lists_models: true, efforts: [] })
const page = (connection: ModelPage['connection'] = null): ModelPage => ({
  providers: [provider('anthropic', 'https://api.anthropic.com'), provider('compatible', null)], connection, outside_allowed: false, running: true, sent: [], never_sent: [], tokens_this_month: 0,
})
const connection: NonNullable<ModelPage['connection']> = {
  provider: 'compatible', address: 'http://host.docker.internal:11434/v1', model: 'm', effort: null, has_key: true, private_approved: true, share_categories: false, use_for_planning: true,
  enabled: false, daily_questions: 10, monthly_tokens: 2000, revision: 3, tested: true, test_result: null, tested_at: null,
}

it('starts with no model chosen and never fills in the stored key', () => {
  expect(draftOf(page()).model).toBe('')
  expect(draftOf(page(connection)).key).toBe('')
})
it('sends back what it was given, with the revision', () => {
  expect(bodyOf(draftOf(page(connection)), 3)).toEqual({
    provider: 'compatible', address: 'http://host.docker.internal:11434/v1', model: 'm', effort: null, key: null, private_approved: true, share_categories: false, use_for_planning: true,
    daily_questions: 10, monthly_tokens: 2000, expected_revision: 3,
  })
})
it('says what state the connection is in', () => {
  expect(modelState(page()).word).toBe('No model is connected')
  expect(modelState(page(connection)).word).toBe('Tested, and switched off')
  expect(modelState(page({ ...connection, enabled: true })).word).toBe('On, with m')
  expect(needsTest(page({ ...connection, tested: false }), false)).toBe(true)
  expect(needsTest(page(connection), true)).toBe(true)
})
