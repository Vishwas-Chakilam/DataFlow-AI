import { useEffect, useRef, useState, type ReactNode } from 'react'
import { fieldErrors } from '../../api/errors'
import { Dialog, ErrorNote, Field } from '../../components/ui'

export interface Entry { name: string; note: string }

/** Name and note, for saving a file to the library and for changing an entry later. */
export function EntryDialog({ title, action, initial, error, busy, onSubmit, onClose, children }: {
  title: string; action: string; initial: Entry; error: unknown; busy: boolean; onSubmit: (entry: Entry) => void; onClose: () => void; children?: ReactNode
}) {
  const [name, setName] = useState(initial.name)
  const [note, setNote] = useState(initial.note)
  const box = useRef<HTMLInputElement>(null)
  useEffect(() => box.current?.select(), []) // opening a dialog focuses its first button, so this comes after
  const fields = fieldErrors(error)
  return (
    <Dialog title={title} onClose={onClose}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); if (name.trim()) onSubmit({ name: name.trim(), note: note.trim() }) }}>
        {children}
        <Field label="Name" error={fields.name}>
          {(props) => <input {...props} ref={box} maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <Field label="Note" optional hint="What it is good for, and anything to watch out for." error={fields.note}>
          {(props) => <textarea {...props} rows={3} maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} />}
        </Field>
        {Boolean(error) && !fields.name && !fields.note && <ErrorNote error={error} />}
        <div className="actions">
          <button type="submit" className="btn primary" disabled={!name.trim() || busy}>{action}</button>
          <button type="button" className="btn quiet" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Dialog>
  )
}
