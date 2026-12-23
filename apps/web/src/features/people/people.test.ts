import { describe, expect, it } from 'vitest'
import { accessWords, joinLink } from './people'

describe('people', () => {
  it('keeps the token of a link out of what browsers send', () => {
    const link = new URL(joinLink('https://data.example.com', 'a-b_c'))
    expect(link.hash).toBe('#a-b_c')
    expect(link.pathname + link.search).toBe('/join')
  })
  it('says what a person can reach', () => {
    expect(accessWords({ can_access_raw: false, can_download_models: false })).toBe('No raw data or model downloads')
    expect(accessWords({ can_access_raw: false, can_download_models: true })).toBe('Model downloads, no raw data')
  })
})
