/** 新格式回收只提交身份；正文、阅读和聊天由后端同库保留，不再跨浏览器复制。 */
import { repositoryJson, repositoryRequest } from '@/services/noteRepository'
import type { TrashItem, TrashList } from '@/services/taskTrash'
import { useNoteRepository } from './index'
import { readingPositions } from '@/store/readingPosition'

interface StoredTrash {
  id: string; note_id: string; state: string; created: number; expires: number; error: string | null
  snapshot: { head: string | null; generation?: number; membership: { group_id: string | null } | null }
  title?: string; logical_bytes?: number
}
interface StoredList { items: StoredTrash[]; logical_bytes: number; quota_bytes: number; unconfirmed?: unknown[] }
const path = (id: string) => '/note-repository/trash/' + encodeURIComponent(id)
const project = (item: StoredTrash): TrashItem => ({ id: item.id, task_id: item.note_id,
  generation: item.snapshot.generation, state: item.state, created_at: item.created, expires_at: item.expires,
  error: item.error ?? (item.state === 'capacity' ? 'capacity' : ''), logical_bytes: item.logical_bytes ?? 0, removed_bytes: 0,
  retained_count: 0, retained_reasons: [], mode: 'trash', title: item.title || item.note_id,
  group_id: item.snapshot.membership?.group_id ?? '__ungrouped__' })
const projectList = (value: StoredList): TrashList => ({ ...value, items: value.items.map(project) })

export const listRepositoryTrash = async () => projectList(await repositoryRequest<StoredList>('/note-repository/trash'))

const refreshed = async (message: string) => {
  if (!await useNoteRepository.getState().refresh()) throw new Error(message)
}
const accepted = (item: StoredTrash) => {
  if (['archived', 'purged'].includes(item.state)) readingPositions.confirmTrash(item.note_id)
}

export async function recycleRepositoryNote(noteId: string, generation: number) {
  const state = useNoteRepository.getState()
  const note = state.notes[noteId]
  if (note && (note.run?.generation ?? 0) !== generation) throw new Error('笔记或任务已更新，请刷新后重新确认回收。')
  const existing = (await repositoryRequest<StoredList>('/note-repository/trash')).items.find(item => item.note_id === noteId)
  if (existing) {
    if ((existing.snapshot.generation ?? 0) !== generation || (note && existing.snapshot.head !== note.head))
      throw new Error('笔记或任务已更新，请刷新后重新确认回收。')
    await readingPositions.prepareTrash([noteId])
    accepted(existing)
    await refreshed('已有回收记录，请刷新历史核对结果。')
    return project(existing)
  }
  if (!note || (note.run?.generation ?? 0) !== generation) throw new Error('笔记或任务已更新，请刷新后重新确认回收。')
  await readingPositions.prepareTrash([noteId])
  const itemId = crypto.randomUUID()
  let result: StoredTrash
  try {
    result = await repositoryJson<StoredTrash>('/note-repository/notes/' + encodeURIComponent(noteId) + '/trash', 'POST', {
      item_id: itemId, expected_head: note.head, expected_generation: generation,
    })
  } catch {
    // 传输失败不等于未提交；只读核对既有记录，不重发回收写请求。
    let known: StoredList
    try { known = await repositoryRequest<StoredList>('/note-repository/trash') }
    catch { throw new Error('后台回收结果尚未确认，阅读改动保留；请在回收站核对') }
    const found = known.items.find(item => item.note_id === noteId)
    if (found) result = found
    else {
      await refreshed('回收结果待确认，请刷新历史。')
      if (useNoteRepository.getState().notes[noteId]?.head === note.head)
        await readingPositions.releaseTrash(noteId, true)
      throw new Error('回收结果待确认，请刷新状态。')
    }
  }
  if (result.id !== itemId || result.note_id !== noteId || result.snapshot.head !== note.head || (result.snapshot.generation ?? 0) !== generation)
    throw new Error('回收记录与当前笔记不匹配，请刷新后核对。')
  accepted(result)
  await refreshed('后台回收已提交，历史刷新尚未确认；请核对，不要重复删除')
  return project(result)
}

export async function maintainRepositoryTrash() {
  const before = await repositoryRequest<StoredList>('/note-repository/trash')
  before.items.forEach(accepted)
  await readingPositions.prepareTrash(before.items.filter(item => item.state === 'waiting').map(item => item.note_id))
  const result = await repositoryJson<StoredList>('/note-repository/trash/maintain', 'POST', {})
  result.items.forEach(accepted)
  await refreshed('后台回收维护已提交，历史刷新尚未确认；请只读核对')
  if (result.unconfirmed?.length) throw new Error('部分回收收尾未确认，恢复资料仍保留')
  return projectList(result)
}

export async function restoreRepositoryTrash(item: TrashItem, destination?: string) {
  const restored = await repositoryJson<StoredTrash>(path(item.id) + '/restore', 'POST', {
    group_confirmed: destination !== undefined, target_group: destination === '__ungrouped__' ? null : destination ?? null,
  })
  if (restored.id !== item.id || restored.note_id !== item.task_id || restored.state !== 'restored')
    throw new Error('后台恢复结果身份尚未确认，请只读核对')
  await readingPositions.releaseTrash(item.task_id)
  if (!await useNoteRepository.getState().refresh()) throw new Error('恢复结果已提交，历史刷新尚未确认，请只读核对')
}

export async function purgeRepositoryTrash(item: TrashItem) {
  // 稳定操作ID使传输结果不确定后的明确重试不重复清理。
  await repositoryJson(path(item.id) + '/purge', 'POST', { operation_id: 'purge:' + item.id, confirmed: true })
  readingPositions.confirmTrash(item.task_id)
  await refreshed('后台清理已提交，历史刷新尚未确认；请只读核对')
  return { ...item, state: 'purged', removed_bytes: 0 }
}

export async function resolveRepositoryCapacity(item: TrashItem, permanent: boolean) {
  await repositoryJson(path(item.id) + '/capacity', 'POST', { operation_id: 'purge:' + item.id, permanent })
  if (permanent) readingPositions.confirmTrash(item.task_id)
  else await readingPositions.releaseTrash(item.task_id, true)
  await refreshed('后台容量选择已提交，历史刷新尚未确认；请只读核对')
}
