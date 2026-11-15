import request from '@/utils/request'
import type { Task, GroupMeta } from '@/store/taskStore'
import type { GroupOrder } from '@/pages/HomePage/utils/taskOrder'
import type { ReadingPosition } from '@/pages/HomePage/utils/readingPosition'
import type { Source } from '@/store/learningAgentStore/types'
import { isNoteRepository } from '@/store/noteRepository'

export interface ImportedState {
  tasks: Task[]
  currentTaskId: string | null
  groups: GroupMeta[]
  assignments: Record<string, string>
  groupOrder: GroupOrder
}
export interface StagedImport {
  id: string
  tasks: number
  reading: number
  images: number
}
export interface HistoryPackage {
  id: string
  manifest_hash: string
  tasks: number
  images: number
  reading: number
  available_images?: number
  image_gaps?: { path: string; reason: 'source_not_found'; owners: string[] }[]
  resume: { task_id: string; generation: number; reason: string; model_name: string }[]
}
export const listHistoryPackages = (): Promise<{ packages: HistoryPackage[] }> =>
  request.get('/project-data/history-packages')
export const activateHistoryPackage = (
  value: HistoryPackage,
  confirmImageGaps = false
): Promise<{
  id: string
  manifest_hash: string
  state: ImportedState
  reading: { key: string; value: ReadingPosition }[]
}> =>
  request.post('/project-data/history-packages/activate', {
    package_id: value.id,
    manifest_hash: value.manifest_hash,
    confirm_image_gaps: confirmImageGaps,
  })
export const confirmHistorySaved = (value: HistoryPackage): Promise<{ saved: boolean }> =>
  request.post('/project-data/history-packages/saved', {
    package_id: value.id,
    manifest_hash: value.manifest_hash,
  })
export const bindHistoryModel = (
  taskId: string,
  generation: number,
  modelId: string
): Promise<{ saved: boolean }> =>
  request.post('/project-data/history-packages/model', {
    task_id: taskId,
    generation,
    model_id: modelId,
    confirm_equivalent: true,
  })
export const stageProjectData = (snapshot: unknown): Promise<StagedImport> =>
  request.post('/project-data/stage', { snapshot, confirm_import: true })
export const activateProjectData = (
  id: string
): Promise<{
  id: string
  state: ImportedState
  reading: { key: string; value: ReadingPosition }[]
}> => request.post(`/project-data/imports/${encodeURIComponent(id)}/activate`)
export const freezeProjectSources = (
  notes: { task_id: string; title: string; content: string; version: string }[]
): Promise<{ items: Source[] }> =>
  request.post('/project-data/sources', { notes: isNoteRepository ? notes.map(note => ({ task_id: note.task_id, version: note.version })) : notes, confirm_scope: true })
