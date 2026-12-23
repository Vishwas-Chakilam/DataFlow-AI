import { useState } from 'react'
import type { DatasetVersion } from '../../../api/types'
import { Icon } from '../../../components/Icon'
import { CombineDialog } from './CombineDialog'
import { choices } from './recipe'

export function CombineFiles({ projectId, versions }: { projectId: string; versions: DatasetVersion[] }) {
  const [open, setOpen] = useState(false)
  const files = choices(versions)
  if (files.length < 2) return null
  return <>
    <button type="button" className="btn small" onClick={() => setOpen(true)}><Icon name="plus" size={15} />Combine files</button>
    {open && <CombineDialog projectId={projectId} files={files} onClose={() => setOpen(false)} />}
  </>
}
