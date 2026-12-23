import { sha256 } from '@noble/hashes/sha2.js'
import { bytesToHex } from '@noble/hashes/utils.js'
import { api, call, getCsrfToken } from './client'
import { toApiError } from './errors'
import type { DatasetVersion } from './types'

const CHUNK = 4 * 1024 * 1024

export type UploadStep = 'fingerprint' | 'send' | 'confirm'
export type OnProgress = (step: UploadStep, fraction: number) => void

/** Hash in slices so a large file never sits in memory whole. */
async function fingerprint(file: File, signal: AbortSignal, onProgress: (fraction: number) => void): Promise<string> {
  const hash = sha256.create()
  for (let offset = 0; offset < file.size; offset += CHUNK) {
    signal.throwIfAborted()
    hash.update(new Uint8Array(await file.slice(offset, offset + CHUNK).arrayBuffer()))
    onProgress(Math.min(1, (offset + CHUNK) / file.size))
  }
  return bytesToHex(hash.digest())
}

/** fetch cannot report upload progress, so the bytes go through XMLHttpRequest. */
function send(url: string, token: string, file: File, signal: AbortSignal, onProgress: (fraction: number) => void): Promise<void> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    request.open('PUT', url)
    request.responseType = 'json'
    request.setRequestHeader('content-type', 'application/octet-stream')
    request.setRequestHeader('x-csrf-token', getCsrfToken())
    request.setRequestHeader('x-upload-token', token)
    request.upload.onprogress = (event) => { if (event.lengthComputable) onProgress(event.loaded / event.total) }
    request.onload = () => (request.status < 300 ? resolve() : reject(toApiError(request.status, request.response)))
    request.onerror = () => reject(toApiError(0, null))
    request.onabort = () => reject(new DOMException('Upload cancelled', 'AbortError'))
    signal.addEventListener('abort', () => request.abort(), { once: true })
    request.send(file)
  })
}

export async function uploadDataset(projectId: string, file: File, signal: AbortSignal, onProgress: OnProgress): Promise<DatasetVersion> {
  onProgress('fingerprint', 0)
  const digest = await fingerprint(file, signal, (f) => onProgress('fingerprint', f))
  const ticket = await call(api.POST('/api/v1/uploads', { body: { project_id: projectId, filename: file.name, bytes: file.size }, signal }))
  onProgress('send', 0)
  await send(`/api/v1/uploads/${ticket.id}/content`, ticket.upload_token, file, signal, (f) => onProgress('send', f))
  onProgress('confirm', 0)
  return call(api.POST('/api/v1/uploads/{upload_id}/complete', {
    params: { path: { upload_id: ticket.id } }, body: { bytes: file.size, sha256: digest },
  }))
}
