import type { components } from './schema'
import type { Diagnostic } from './types'

type ErrorBody = components['schemas']['ErrorBody']

export class ApiError extends Error {
  readonly status: number
  readonly body: ErrorBody

  constructor(status: number, body: ErrorBody) {
    super(body.message)
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }

  get code() {
    return this.body.code
  }
}

const OFFLINE: ErrorBody = {
  code: 'offline', message: 'DataFlowAI cannot be reached.', retryable: true, correlation_id: '', details: {},
}

function isErrorBody(value: unknown): value is ErrorBody {
  return typeof value === 'object' && value !== null && 'code' in value && 'message' in value
}

/** Turn whatever a failed request produced into one error shape. Status 0 means no answer arrived. */
export function toApiError(status: number, body: unknown): ApiError {
  if (isErrorBody(body)) return new ApiError(status, { ...body, details: body.details ?? {} })
  if (status === 0 || status === 502 || status === 503 || status === 504) return new ApiError(status, OFFLINE)
  if (status === 413) return new ApiError(status, { ...OFFLINE, code: 'limit_exceeded', message: 'This file is too large.', retryable: false })
  return new ApiError(status, { ...OFFLINE, code: 'internal', message: 'Something went wrong.' })
}

export type FieldErrors = Record<string, string>

/**
 * Messages by form field. The server sends `{field, message}` for invalid values, and bare budget
 * field names when a budget is above the organization's limit.
 */
export function fieldErrors(error: unknown): FieldErrors {
  const fields = error instanceof ApiError ? error.body.details?.fields : undefined
  if (!Array.isArray(fields)) return {}
  const found: FieldErrors = {}
  for (const item of fields as unknown[]) {
    if (typeof item === 'string') found[`budget.${item}`] = 'This is above your organization’s limit.'
    else if (typeof item === 'object' && item !== null && 'field' in item && 'message' in item) {
      found[String(item.field)] ??= plainMessage(String(item.message))
    }
  }
  return found
}

/** Validator text is written for developers; the common cases get plain words. */
function plainMessage(message: string): string {
  const text = message.replace(/^Value error, /, '')
  if (/^Field required|at least 1 (item|character)/.test(text)) return 'This is needed.'
  if (/positive_label is required/.test(text)) return 'Say which value of the outcome you want to predict.'
  if (/target cannot also be a feature/.test(text)) return 'The outcome cannot also be a known field.'
  return text.charAt(0).toUpperCase() + text.slice(1) + (/[.!?]$/.test(text) ? '' : '.')
}

export function diagnosticsOf(error: unknown): Diagnostic[] {
  const found = error instanceof ApiError ? error.body.details?.diagnostics : undefined
  return Array.isArray(found) ? (found as Diagnostic[]) : []
}
