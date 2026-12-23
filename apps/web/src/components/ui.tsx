import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { ApiError } from '../api/errors'
import { Icon, type IconName } from './Icon'
import type { Label } from './words'

export function Status({ label, small }: { label: Label; small?: boolean }) {
  return <span className={`status tone-${label.tone}`}><Icon name={label.icon} size={small ? 15 : 17} />{label.word}</span>
}

export function PageHead({ title, lead, children }: { title: ReactNode; lead?: ReactNode; children?: ReactNode }) {
  return (
    <header className="page-head">
      <div className="page-title"><h1>{title}</h1>{lead && <p className="lead">{lead}</p>}</div>
      {children && <div className="actions">{children}</div>}
    </header>
  )
}

export function Empty({ icon, title, children, action }: { icon: IconName; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <span className="tile"><Icon name={icon} /></span>
      <h2>{title}</h2>
      {children && <div className="muted">{children}</div>}
      {action && <div className="actions">{action}</div>}
    </div>
  )
}

/** Says what happened, what to do next, and gives the ID support would ask for. */
export function ErrorNote({ error, retry, title }: { error: unknown; retry?: () => void; title?: string }) {
  const known = error instanceof ApiError ? error : null
  const message = known?.message ?? 'Something went wrong in this page.'
  const next = known?.code === 'offline' ? 'Check your connection. Your work on the server is safe.'
    : known?.status === 403 || known?.status === 404 ? null
      : known?.body.retryable ? 'Try again in a moment.' : null
  // A refusal explains itself; the reference is for failures that someone has to look into.
  const reference = known && ![401, 409, 410, 422, 429].includes(known.status) ? known.body.correlation_id : ''
  return (
    <div className="note tone-problem" role="alert">
      <Icon name="alert" />
      <div>
        {title && <strong>{title} </strong>}{message} {next}
        {reference && <p className="hint">If this keeps happening, quote reference <code className="wrap">{reference}</code>.</p>}
      </div>
      {retry && <button type="button" className="btn small" onClick={retry}>Try again</button>}
    </div>
  )
}

export function Note({ tone = 'neutral', icon = 'info', children, action }: { tone?: 'neutral' | 'attention' | 'good' | 'active'; icon?: IconName; children: ReactNode; action?: ReactNode }) {
  return <div className={`note tone-${tone}`}><Icon name={icon} /><div>{children}</div>{action}</div>
}

export function Skeleton({ rows = 4, height = 20 }: { rows?: number; height?: number }) {
  return (
    <div className="skeleton" role="status" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => <span key={i} style={{ height, width: `${[100, 86, 94, 72][i % 4]}%` }} />)}
    </div>
  )
}

interface QueryLike<T> { data: T | undefined; error: unknown; isPending: boolean; refetch: () => unknown }

/** One place for loading and failed reads. A refetch that fails keeps showing the last good data. */
export function Load<T>({ query, rows, children }: { query: QueryLike<T>; rows?: number; children: (data: T) => ReactNode }) {
  if (query.data !== undefined) return <>{children(query.data)}</>
  if (query.isPending) return <Skeleton rows={rows} />
  return <ErrorNote error={query.error} retry={() => void query.refetch()} />
}

interface FieldProps { id: string; 'aria-describedby'?: string; 'aria-invalid'?: boolean }

export function Field({ label, hint, error, optional, children }: {
  label: ReactNode; hint?: ReactNode; error?: string; optional?: boolean; children: (props: FieldProps) => ReactNode
}) {
  const id = useId()
  const described = [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(' ')
  return (
    <div className="field">
      <label htmlFor={id}>{label}{optional && <span className="muted"> (optional)</span>}</label>
      {hint && <p className="hint" id={`${id}-hint`}>{hint}</p>}
      {children({ id, 'aria-describedby': described || undefined, 'aria-invalid': error ? true : undefined })}
      {error && <FieldError id={`${id}-error`}>{error}</FieldError>}
    </div>
  )
}

export function FieldError({ id, children }: { id?: string; children: ReactNode }) {
  return <p className="field-error" id={id}><Icon name="alert" size={15} />{children}</p>
}

/** A row of mutually exclusive choices, built on radio inputs so the keyboard works as expected. */
export function Segmented<T extends string>({ name, legend, value, options, onChange, hideLegend, disabled }: {
  name: string; legend: string; value: T | null; options: { value: T; label: string }[]; onChange: (value: T) => void; hideLegend?: boolean; disabled?: boolean
}) {
  return (
    <fieldset className="segmented" disabled={disabled}>
      <legend className={hideLegend ? 'sr-only' : undefined}>{legend}</legend>
      <div>
        {options.map((o) => (
          <label key={o.value}>
            <input type="radio" name={name} checked={value === o.value} onChange={() => onChange(o.value)} />
            <span>{o.label}</span>
          </label>
        ))}
      </div>
    </fieldset>
  )
}

/** The native dialog brings focus trapping, Escape and focus return. */
export function Dialog({ title, onClose, children, sheet }: { title: string; onClose: () => void; children: ReactNode; sheet?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()
  useEffect(() => {
    const dialog = ref.current
    if (!dialog || dialog.open) return
    dialog.showModal()
    // The browser picks the first control, which is Close. In a form, start at the first field instead.
    dialog.querySelector<HTMLElement>('input, select, textarea')?.focus()
  }, [])
  return (
    <dialog ref={ref} className={sheet ? 'sheet' : 'dialog'} aria-labelledby={id} onClose={onClose}
      onClick={(e) => { if (e.target === ref.current) ref.current.close() }}>
      <div className="dialog-body">
        <header>
          <h2 id={id}>{title}</h2>
          <button type="button" className="btn icon-only quiet" aria-label="Close" onClick={() => ref.current?.close()}><Icon name="close" /></button>
        </header>
        {children}
      </div>
    </dialog>
  )
}

export function CopyBlock({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      setTimeout(() => setCopied(false), 1800)
    } catch {
      setCopied(false) // clipboard access can be refused; the text stays selectable
    }
  }
  return (
    <div className="copy-block">
      <pre tabIndex={0} aria-label={label}>{text}</pre>
      <button type="button" className="btn small" onClick={() => void copy()}><Icon name={copied ? 'check' : 'copy'} size={15} />{copied ? 'Copied' : 'Copy'}</button>
      <span className="sr-only" aria-live="polite">{copied ? 'Copied' : ''}</span>
    </div>
  )
}

export function Digest({ value }: { value: string }) {
  return <code className="digest" title={value}>{value.slice(0, 12)}</code>
}

export interface Part { label: string; value: number; tone: 'kept' | 'merged' | 'held' | 'rejected' | 'missing' | 'soft' }

/** One whole split into parts. The figures sit beside it, so the bar itself carries no text. */
export function Proportion({ parts, total, label }: { parts: Part[]; total: number; label: string }) {
  return (
    <span className="proportion" role="img" aria-label={label}>
      {parts.filter((p) => p.value > 0).map((p) => <span key={p.label} className={`part-${p.tone}`} style={{ flexGrow: p.value / (total || 1) }} />)}
    </span>
  )
}

/** Panel with the aurora. Reserved for sign-in, the first upload and a model that is ready. */
export function Aurora({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <section className={`aurora ${className}`}><div className="aurora-content">{children}</div></section>
}
