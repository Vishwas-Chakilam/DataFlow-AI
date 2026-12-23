import { useState } from 'react'
import { Field } from '../../components/ui'

/** Uncontrolled, so that a password manager can fill it. The form reads it by `name`. */
export function PasswordField({ label, name, isNew, error }: { label: string; name: string; isNew?: boolean; error?: string }) {
  const [shown, setShown] = useState(false)
  return (
    <Field label={label} hint={isNew && 'At least 12 characters. Several unrelated words work well.'} error={error}>
      {(props) => (
        <div className="password">
          <input {...props} name={name} type={shown ? 'text' : 'password'} autoComplete={isNew ? 'new-password' : 'current-password'}
            required maxLength={200} autoCapitalize="none" spellCheck={false} />
          <button type="button" className="btn quiet small" aria-label={`${shown ? 'Hide' : 'Show'} ${label.toLowerCase()}`} onClick={() => setShown(!shown)}>{shown ? 'Hide' : 'Show'}</button>
        </div>
      )}
    </Field>
  )
}

/** The text a form holds, by field name. */
export function formText(form: HTMLFormElement): (name: string) => string {
  const data = new FormData(form)
  return (name) => String(data.get(name) ?? '')
}
