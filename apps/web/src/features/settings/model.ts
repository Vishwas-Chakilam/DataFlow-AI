import type { components } from '../../api/schema'
import type { Label } from '../../components/words'

type Schemas = components['schemas']
export type ModelPage = Schemas['ModelPage']
export type ModelChange = Schemas['ModelConnectionChange']
type Effort = NonNullable<ModelChange['effort']>

export const EFFORT: Record<Effort, string> = { none: 'Off', low: 'A little', medium: 'More', high: 'Most' }

/** The form. The key is only what someone types now; the stored one is never sent to the browser. */
export interface Draft {
  provider: ModelChange['provider']; address: string; key: string; model: string; effort: Effort | ''
  approved: boolean; categories: boolean; planning: boolean; questions: string; tokens: string
}

export function draftOf({ connection: c, providers }: ModelPage): Draft {
  if (!c) return { provider: providers[0]!.provider, address: '', key: '', model: '', effort: '', approved: false, categories: false, planning: false, questions: '200', tokens: '5000000' }
  return {
    provider: c.provider, address: providers.find((p) => p.provider === c.provider)?.address === null ? c.address : '', key: '', model: c.model ?? '', effort: c.effort ?? '',
    approved: c.private_approved, categories: c.share_categories, planning: c.use_for_planning, questions: String(c.daily_questions), tokens: String(c.monthly_tokens),
  }
}

export const bodyOf = (d: Draft, revision: number | null): ModelChange => ({
  provider: d.provider, address: d.address.trim() || null, model: d.model.trim() || null, effort: d.effort || null, key: d.key.trim() || null, private_approved: d.approved,
  share_categories: d.categories, use_for_planning: d.planning, daily_questions: Number(d.questions), monthly_tokens: Number(d.tokens), expected_revision: revision,
})

export const needsTest = ({ connection }: ModelPage, dirty: boolean) => dirty || !connection?.tested

export function modelState({ connection: c }: ModelPage): Label {
  if (!c) return { word: 'No model is connected', tone: 'neutral', icon: 'info' }
  if (c.enabled) return { word: `On, with ${c.model}`, tone: 'good', icon: 'done' }
  if (c.tested) return { word: 'Tested, and switched off', tone: 'neutral', icon: 'pause' }
  return { word: 'Off until it passes the test', tone: 'attention', icon: 'alert' }
}
