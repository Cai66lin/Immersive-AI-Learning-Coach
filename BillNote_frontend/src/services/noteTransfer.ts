import { apiUrl } from '@/utils/apiBase'
import { repositoryJson, repositoryRequest } from './noteRepository'

export type TransferState = 'queued' | 'working' | 'uploading' | 'ready' | 'publishing' | 'completed' | 'cancelling' | 'cancelled' | 'failed' | 'interrupted'
export interface TransferConflict {
  reason?: string
  family: string
  key: string
  blocking: boolean
  choices: string[]
}
export interface TransferOperation {
  id: string
  kind: 'import' | 'export'
  state: TransferState
  phase: string
  error: string | null
  request: { note_ids?: string[] | null; profile?: 'complete' | 'results' }
  progress: {
    counts?: Record<string, number>
    resources_done?: number
    resources?: number
    archive_bytes?: number
    archive_sha256?: string
    artifact_cleaned?: boolean
    source_sequence?: number
    conflicts?: TransferConflict[]
    confirmation_token?: string
    package_format?: string
    source_summary?: Record<string, number>
  }
  result: { bytes?: number; sha256?: string; saved?: boolean } | null
}
const operationPath = (id: string) => '/note-transfer/operations/' + encodeURIComponent(id)
const importPath = (id: string) => '/note-transfer/imports/' + encodeURIComponent(id)
export const noteTransfer = {
  list: () => repositoryRequest<{ operations: TransferOperation[] }>('/note-transfer/operations'),
  get: (id: string) => repositoryRequest<TransferOperation>(operationPath(id)),
  export: (id: string, profile: 'complete' | 'results', noteIds?: string[]) =>
    repositoryJson<TransferOperation>('/note-transfer/exports', 'POST', { operation_id: id, profile, note_ids: noteIds ?? null }),
  createImport: (id: string) => repositoryJson<TransferOperation>('/note-transfer/imports', 'POST', { operation_id: id }),
  upload: (id: string, file: File) => repositoryRequest<TransferOperation>(importPath(id) + '/archive', {
    method: 'PUT', headers: { 'Content-Type': 'application/zip' }, body: file,
  }),
  validate: (id: string) => repositoryJson<TransferOperation>(importPath(id) + '/validate', 'POST', {}),
  publish: (id: string, decisions: Record<string, string>, confirmationToken?: string) =>
    repositoryJson<TransferOperation>(importPath(id) + '/publish', 'POST', { confirmed: true, decisions,
      ...(confirmationToken ? { confirmation_token: confirmationToken } : {}) }),
  cancel: (id: string) => repositoryJson<TransferOperation>(operationPath(id) + '/cancel', 'POST', {}),
  cleanup: (id: string) => repositoryJson<{ removed_bytes: number; receipt_retained: boolean }>(operationPath(id) + '/cleanup', 'POST', { confirmed: true }),
  // 浏览器直接下载二进制响应，不先把整个ZIP变成JS内存Blob。
  downloadUrl: (id: string) => apiUrl('/note-transfer/exports/' + encodeURIComponent(id) + '/archive'),
}
