import { apiUrl } from '@/utils/apiBase'
import type { TaskQueueState } from './taskControlTypes'

export class RepositoryRequestError extends Error {
  constructor(public readonly category: string, public readonly uncertain = false,
    public readonly details: { path?: (string | number)[]; line?: number; expected?: string; actual?: string }[] = []) {
    super(category)
  }
}

/** 独立协议不经过旧JSON包裹拦截器，也不内置重试或隐式模型请求。 */
export async function repositoryRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(apiUrl(path), { ...options, credentials: 'omit', cache: 'no-store' })
  } catch {
    throw new RepositoryRequestError('transport_unknown', options.method !== undefined && options.method !== 'GET')
  }
  let value: unknown
  try { value = await response.json() } catch {
    throw new RepositoryRequestError('invalid_response', options.method !== undefined && options.method !== 'GET')
  }
  if (!response.ok) {
    const category = value && typeof value === 'object' && 'code' in value && typeof value.code === 'string'
      ? value.code : 'request_rejected'
    throw new RepositoryRequestError(category, false, value && typeof value === 'object' && 'details' in value && Array.isArray(value.details) ? value.details : [])
  }
  return value as T
}

export const repositoryJson = <T,>(path: string, method: string, value: unknown): Promise<T> =>
  repositoryRequest(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value) })

export interface RepositoryRun {
  id: string
  note_id: string
  generation: number
  state: string
  phase: string
  uncertain: number
  failure?: { category: string; http_status?: number } | null
  request: Record<string, unknown>
  source_state?: string | null
}
export interface RevisionPayload {
  markdown: string
  transcript: Record<string, unknown>
  audio_meta: Record<string, unknown>
  completion: Record<string, unknown>
  source: Record<string, unknown>
  form: Record<string, unknown>
  model: Record<string, unknown>
}
export interface RepositoryRevision {
  resource_maps?: NoteResourceMap[]
  id: string
  note_id: string
  parent: string | null
  ordinal: number
  created: number
  payload: RevisionPayload
  resources: string[]
}
export interface RepositoryCover { state: 'available' | 'uncached' | 'failed' | 'none'; resource_id?: string; reason?: string }
export interface RepositoryNote {
  cover?: RepositoryCover
  provenance?: NoteProvenance | null
  id: string
  head: string | null
  created: number
  updated: number
  trashed: number | null
  sequence: number
  metadata: Omit<RevisionPayload, 'markdown' | 'transcript'>
  run: RepositoryRun | null
  queue?: TaskQueueState | null
}
export interface NoteResourceMap {
  revision_id: string
  original: string
  resource_id: string | null
  state: 'ready' | 'source_missing'
  evidence: { path: string; reason: string }
}
export interface NoteProvenance {
  source_id: string
  task_id: string
  snapshot_id: string
  payload: { source_status: string; source_generation: number | null; title: string; resume_reason: string; created_at?: unknown }
  details?: { form?: Record<string, unknown>; transcript?: Record<string, unknown>; audio_meta?: Record<string, unknown> }
}
export interface SourceDeletion { source_id: string; task_id: string; note_id: string; sequence: number }
export interface RepositoryDetail extends Omit<RepositoryNote, 'metadata'> {
  revisions: RepositoryRevision[]
  membership: RepositoryMembership | null
}
export interface RepositoryGroup { id: string; name: string; created?: number; metadata?: { kind?: 'manual' | 'auto'; name?: string; bv?: string; fallbackName?: string } }
export interface RepositoryMembership { note_id: string; group_id: string | null; position: number; automatic?: number }
export interface RepositoryPage {
  notes: RepositoryNote[]
  removed: { id: string; sequence: number; state: 'trashed' | 'purged' }[]
  groups: RepositoryGroup[]
  memberships: RepositoryMembership[]
  sequence: number
  cursor: number
  more: boolean
}
export interface RepositoryAttachment {
  note_id: string; revision_id: string; kind: string; value: unknown; version: number
}
export interface Attachments {
  reading: RepositoryAttachment[]
  drafts: RepositoryAttachment[]
  conversations: { id: string; note_id: string; revision_id: string }[]
  messages: { id: string; conversation_id: string; payload: Record<string, unknown> }[]
}
export interface Saved { saved: boolean; sequence?: number; version?: number }
export interface RevisionChange {
  operation_id: string
  expected_head: string | null
  markdown?: string | null
  restore_revision?: string | null
  related?: { note_id: string; expected_head: string; markdown: string }[]
  dependencies?: Record<string, string>
}
export interface RevisionSaved extends Saved { note_id: string; revision_id: string; digest: string }
export interface KnowledgeHeading {
  level: number; title: string; number: string; parent: string; anchor: string; line: number
}
export interface KnowledgeNote {
  note_id: string; revision_id: string; course_id: string; module_id: string; markdown: string
  structure: { title: string; headings: KnowledgeHeading[]; anchors: string[];
    links: { note_id: string; anchor: string }[] }
  sources: { note_id: string; revision_id: string }[]
  resources?: { id: string; mime: string }[]
}
export interface RepositoryStatus { enabled: boolean; format?: string; authority?: string; sequence?: number }

const notePath = (id: string) => '/note-repository/notes/' + encodeURIComponent(id)
export const noteRepository = {
  revise: (id: string, value: RevisionChange) => repositoryJson<RevisionSaved>(notePath(id) + '/revisions', 'POST', value),
  knowledgePreview: (id: string, expected_head: string, markdown: string) =>
    repositoryJson<{ markdown: string; structure: KnowledgeNote['structure']; related: NonNullable<RevisionChange['related']>; dependencies: Record<string, string> }>(notePath(id) + '/knowledge-preview', 'POST', { expected_head, markdown }),
  knowledge: (courseId: string) => repositoryRequest<{ items: KnowledgeNote[] }>('/note-repository/knowledge/courses/' + encodeURIComponent(courseId)),
  knowledgeExport: (courseId: string, allowedNotes: string[], selection: { note_id?: string; revision_id?: string } = {}) => repositoryJson<{ documents: KnowledgeNote[] }>(
    '/note-repository/knowledge/courses/' + encodeURIComponent(courseId) + '/export', 'POST', { allowed_notes: allowedNotes, ...selection }),
  cacheCover: (id: string, retry = false) => repositoryJson<RepositoryCover>(notePath(id) + '/cover', 'POST', { retry }),
  sourceDeletions: () => repositoryRequest<{ markers: SourceDeletion[] }>('/note-repository/source-deletions'),
  clearSourceDeletion: (marker: SourceDeletion, operationId: string) =>
    repositoryJson<Saved>('/note-repository/source-deletions/clear', 'POST', { source_id: marker.source_id,
      task_id: marker.task_id, expected_sequence: marker.sequence, operation_id: operationId, confirmed: true }),
  resumePlan: (noteId: string, value: { run_id: string; model_id: number | null; model_revision: string | null; operation_id: string; confirmed: boolean }) =>
    repositoryJson<Saved>(notePath(noteId) + '/resume-plan', 'POST', value),
  uploads: () => repositoryRequest<{ uploads: { id: string; label: string; created: number; bytes: number }[] }>('/note-repository/uploads'),
  discardUpload: (id: string) => repositoryRequest<Saved>('/note-repository/uploads/' + encodeURIComponent(id), { method: 'DELETE' }),
  status: () => repositoryRequest<RepositoryStatus>('/note-repository/status'),
  list: (after = 0) => repositoryRequest<RepositoryPage>('/note-repository/notes?after=' + after),
  detail: (id: string) => repositoryRequest<RepositoryDetail>(notePath(id)),
  attachments: (id: string) => repositoryRequest<Attachments>(notePath(id) + '/attachments'),
  create: (id: string, operationId: string) => repositoryJson<Saved & { note_id: string }>('/note-repository/notes', 'POST', { note_id: id, operation_id: operationId }),
  attachment: (id: string, family: 'reading' | 'drafts', value: {
    revision_id: string; kind: string; value: unknown; expected_version: number; operation_id: string
  }) => repositoryJson<Saved>(notePath(id) + '/attachments/' + family, 'PUT', value),
  groups: (value: { groups: RepositoryGroup[]; memberships: RepositoryMembership[]; expected_sequence: number; operation_id: string }) =>
    repositoryJson<Saved>('/note-repository/groups', 'PUT', value),
  message: (id: string, value: { revision_id: string; conversation_id: string; message_id: string; payload: Record<string, unknown> }) =>
    repositoryJson<Saved>(notePath(id) + '/messages', 'POST', value),
  clearChat: (id: string, operationId: string) => repositoryJson<Saved>(notePath(id) + '/clear-chat', 'POST', { operation_id: operationId }),
}
