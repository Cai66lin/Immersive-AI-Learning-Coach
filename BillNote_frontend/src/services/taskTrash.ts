import request from '@/utils/request'
import type { Task, GroupMeta } from '@/store/taskStore'
import type { ChatMessage } from '@/store/chatStore'
import type { ReadingPosition } from '@/pages/HomePage/utils/readingPosition'
import { isNoteRepository } from '@/store/noteRepository'
import { listRepositoryTrash } from '@/store/noteRepository/trash'

export interface TrashReferences {
  complete: boolean
  revision: string
  tasks: { id: string; images: string[]; video_ids: string[] }[]
}
export interface TrashSnapshot {
  operation_id: string
  task: Task
  context: { group_id: string; assignment?: string; group?: GroupMeta; order: string[]; was_current: boolean }
  reading: { key: string; value: ReadingPosition }[]
  chat: { messages: ChatMessage[]; draft: string }
  mode: 'trash' | 'permanent'
}
export interface TrashItem {
  id: string; task_id: string; generation?: number | null; state: string; created_at: number
  archived_at?: number; expires_at?: number; error: string; logical_bytes: number
  removed_bytes: number; retained_count: number; retained_reasons: string[]; mode: 'trash' | 'permanent'
  title: string; group_id?: string
}
export interface TrashList { items: TrashItem[]; quota_bytes: number; logical_bytes: number }
const path = (id: string) => `/task-trash/${encodeURIComponent(id)}`
export const listTaskTrash = (): Promise<TrashList> => isNoteRepository ? listRepositoryTrash() : request.get('/task-trash')
export const archiveTask = (snapshot: TrashSnapshot, references: TrashReferences): Promise<TrashItem> =>
  request.post('/task-trash/archive', { ...snapshot, references })
export const settleTaskTrash = (id: string, references: TrashReferences): Promise<TrashItem> => request.post(`${path(id)}/settle`, { references })
export const commitTaskRemoval = (id: string, references: TrashReferences): Promise<TrashItem> => request.post(`${path(id)}/removed`, { references })
export const restoreTaskTrash = (id: string): Promise<TrashItem & { snapshot: TrashSnapshot }> => request.post(`${path(id)}/restore`)
export const commitTaskRestore = (id: string): Promise<TrashItem> => request.post(`${path(id)}/restored`)
export const purgeTaskTrash = (id: string, references: TrashReferences): Promise<TrashItem> => request.post(`${path(id)}/purge`, { references })
export const maintainTaskTrash = (references: TrashReferences): Promise<TrashList> => request.post('/task-trash/maintain', { references })
export const permanentCapacity = (id: string, snapshot: TrashSnapshot, references: TrashReferences): Promise<TrashItem> => request.post(`${path(id)}/permanent`, { ...snapshot, references })
export const cancelCapacity = (id: string): Promise<TrashItem> => request.post(`${path(id)}/cancel-capacity`)
