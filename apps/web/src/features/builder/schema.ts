import type { NodeSpec } from '../../api/types'
import { humanize } from '../../components/format'

/** A stage's settings, read from the JSON schema the registry publishes. */
export interface ParamField {
  name: string
  label: string
  hint?: string
  kind: 'boolean' | 'choice' | 'choices' | 'number' | 'integer' | 'text' | 'column' | 'column_map'
  options: string[]
  nullable: boolean
  initial: unknown
  min?: number
  max?: number
  /** The minimum itself is not allowed. */
  above?: number
  /** Stored as a fraction, shown as a percentage. */
  share: boolean
}

type Json = Record<string, unknown>
const isObject = (value: unknown): value is Json => typeof value === 'object' && value !== null && !Array.isArray(value)
const number = (value: unknown) => (typeof value === 'number' ? value : undefined)
const strings = (value: unknown) => (Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [])

function kindOf(schema: Json): ParamField['kind'] {
  if (schema['x-luna-column']) return 'column'
  if (schema['x-luna-column-map']) return 'column_map'
  if (schema.type === 'boolean' || schema.type === 'number' || schema.type === 'integer') return schema.type
  if (schema.enum) return 'choice'
  if (schema.type === 'array' && isObject(schema.items) && schema.items.enum) return 'choices'
  return 'text'
}

export function paramFields(spec: NodeSpec): ParamField[] {
  const properties = spec.params_schema.properties
  if (!isObject(properties)) return []
  return Object.entries(properties).filter((entry): entry is [string, Json] => isObject(entry[1])).map(([name, own]) => {
    // Optional values arrive as "this type or null".
    const variants = Array.isArray(own.anyOf) ? own.anyOf.filter(isObject) : []
    const schema = { ...variants.find((v) => v.type !== 'null'), ...own }
    const inner = isObject(schema.items) ? schema.items : isObject(schema.additionalProperties) ? schema.additionalProperties : schema
    return {
      name, kind: kindOf(schema), label: typeof own.title === 'string' ? own.title : humanize(name),
      hint: typeof own.description === 'string' ? own.description : undefined,
      options: strings(inner.enum), nullable: variants.some((v) => v.type === 'null'), initial: own.default,
      min: number(schema.minimum), max: number(schema.maximum), above: number(schema.exclusiveMinimum), share: name.endsWith('_fraction'),
    }
  })
}

const trim = (value: number) => Number(value.toPrecision(12))

export const showNumber = (field: ParamField, value: unknown) =>
  typeof value === 'number' ? String(field.share ? trim(value * 100) : value) : ''

/** Read what was typed. An empty box means the default. */
export function readNumber(field: ParamField, text: string): { value?: number; error?: string } {
  if (!text.trim()) return {}
  const typed = Number(text)
  if (!Number.isFinite(typed)) return { error: 'Use a number.' }
  const value = field.share ? trim(typed / 100) : typed
  if (field.kind === 'integer' && !Number.isInteger(value)) return { error: 'Use a whole number.' }
  if ((field.min !== undefined && value < field.min) || (field.max !== undefined && value > field.max) || (field.above !== undefined && value <= field.above)) {
    return { error: `Use ${rangeWord(field)}.` }
  }
  return { value }
}

export function rangeWord(field: ParamField): string {
  const show = (value: number) => `${showNumber(field, value)}${field.share ? '%' : ''}`
  if (field.above !== undefined && field.max !== undefined) return `a number above ${show(field.above)}, up to ${show(field.max)}`
  if (field.min !== undefined && field.max !== undefined) return `a number from ${show(field.min)} to ${show(field.max)}`
  return field.min !== undefined ? `${show(field.min)} or more` : 'a number'
}

const OPTION: Record<string, string> = {
  auto: 'Detect', ',': 'Comma', ';': 'Semicolon', '\t': 'Tab', '|': 'Vertical bar',
  first: 'The first', last: 'The last', quarantine: 'Hold back and continue', review: 'Wait for review', warn: 'Warn and continue',
  linear: 'Linear model', forest: 'Tree ensemble', time: 'By time: test on the latest records', group: 'By group: test on unseen groups', random: 'At random',
  day_first: 'Day first (31/12)', month_first: 'Month first (12/31)',
}
export const optionWord = (value: string) => OPTION[value] ?? humanize(value)

/** A setting as one short piece of text. */
export function paramText(field: ParamField, value: unknown): string {
  if (value === null || value === undefined || value === '') return field.kind === 'column' ? 'From the run setup' : 'Default'
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (typeof value === 'number') return `${field.share ? showNumber(field, value) : value.toLocaleString('en-US', { useGrouping: field.name !== 'seed', maximumFractionDigits: 6 })}${field.share ? '%' : ''}`
  if (Array.isArray(value)) return value.map((v) => optionWord(String(v))).join(', ')
  if (isObject(value)) return Object.entries(value).map(([k, v]) => `${k}: ${optionWord(String(v))}`).join(', ') || 'None'
  return field.kind === 'column' ? String(value) : optionWord(String(value))
}
