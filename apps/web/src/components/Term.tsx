import { useId, useState, type ReactNode } from 'react'
import { GLOSSARY, type TermName } from './glossary'
import './term.css'

/** A word with its explanation: shown on hover, on keyboard focus and on tap. Escape closes it. */
export function Term({ name, children }: { name: TermName; children?: ReactNode }) {
  const id = useId()
  const [open, setOpen] = useState(false)
  const { term, plain, technical } = GLOSSARY[name]
  return (
    <span className="term" onPointerEnter={(e) => { if (e.pointerType === 'mouse') setOpen(true) }} onPointerLeave={(e) => { if (e.pointerType === 'mouse') setOpen(false) }}>
      <button type="button" aria-describedby={open ? id : undefined} onFocus={() => setOpen(true)} onBlur={() => setOpen(false)}
        onClick={() => setOpen(true)} onKeyDown={(e) => { if (e.key === 'Escape') setOpen(false) }}>{children ?? term}</button>
      {open && <span role="tooltip" id={id}>{plain}<small>Technical name: {technical}</small></span>}
    </span>
  )
}

/** All explanations as a list, for a report that is read on paper. */
export const Glossary = ({ names }: { names: TermName[] }) => (
  <dl className="glossary">{names.map((n) => <div key={n}><dt>{GLOSSARY[n].term}</dt><dd>{GLOSSARY[n].plain} <span className="muted">({GLOSSARY[n].technical})</span></dd></div>)}</dl>
)
