import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { queries } from '../../api/queries'
import type { DatasetVersion } from '../../api/types'
import { uploadDataset, type UploadStep } from '../../api/upload'
import { fileProblem } from './file'

export const UPLOAD_STEP: Record<UploadStep, string> = {
  fingerprint: 'Taking a fingerprint of the file', send: 'Uploading', confirm: 'Checking that every byte arrived',
}

/** One upload at a time, with the checks that can be made before anything is sent. */
export function useUpload(projectId: string, onUploaded?: (version: DatasetVersion) => void) {
  const client = useQueryClient()
  const [file, setFile] = useState<File | null>(null)
  const [progress, setProgress] = useState<{ step: UploadStep; fraction: number } | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  const cancel = useRef<AbortController | null>(null)
  useEffect(() => () => cancel.current?.abort(), [])

  async function upload(chosen: File) {
    setError(null)
    try {
      // A file dropped while the limits are still loading waits for them.
      const found = fileProblem(chosen, await client.ensureQueryData(queries.capabilities()))
      setProblem(found)
      if (found) return
    } catch (cause) {
      setError(cause)
      return
    }
    const controller = new AbortController()
    cancel.current = controller
    setFile(chosen)
    try {
      const version = await uploadDataset(projectId, chosen, controller.signal, (step, fraction) => setProgress({ step, fraction }))
      await client.invalidateQueries({ queryKey: queries.datasets(projectId).queryKey })
      void client.invalidateQueries({ queryKey: queries.projects().queryKey })
      onUploaded?.(version)
      setFile(null)
    } catch (cause) {
      if (controller.signal.aborted) setFile(null)
      else setError(cause)
    } finally {
      setProgress(null)
    }
  }

  const choose = (files: FileList | null) => {
    if (!files?.length || progress) return
    if (files.length > 1) { setProblem('Choose one file at a time.'); return }
    void upload(files[0]!)
  }
  return { file, progress, problem, error, choose, cancel: () => cancel.current?.abort(), retry: file ? () => void upload(file) : undefined }
}
