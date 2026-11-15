import { noteRepository, type RepositoryCover } from '@/services/noteRepository'
import { useNoteRepository } from './index'
import { getPersistenceStatus } from '@/store/persistenceStatus'

const pending = new Map<string, Promise<RepositoryCover>>()
const failed = new Map<string, RepositoryCover>()
const failureKey = (id: string) => 'bilinote.repository.cover-failure.v1:' + id
const rememberFailure = (id: string, value: boolean) => {
  try {
    if (value) window.localStorage.setItem(failureKey(id), '1')
    else window.localStorage.removeItem(failureKey(id))
  } catch { /* 无法保存失败标记时仍保留本会话状态，不覆盖业务资料。 */ }
}
export function ensureCover(noteId: string, retry = false): Promise<RepositoryCover> {
  const existing = pending.get(noteId)
  if (existing) return existing
  const note = useNoteRepository.getState().notes[noteId]
  if (!note || getPersistenceStatus().closing) return Promise.resolve({ state: 'none' })
  if (note.cover?.state === 'available' || note.cover?.state === 'none') {
    rememberFailure(noteId, false)
    return Promise.resolve(note.cover)
  }
  try { if (window.localStorage.getItem(failureKey(noteId))) failed.set(noteId, { state: 'failed', reason: 'cover_unavailable' }) } catch { /* 本会话不自动循环请求。 */ }
  if (!retry && (failed.has(noteId) || note.cover?.state === 'failed'))
    return Promise.resolve(failed.get(noteId) ?? note.cover!)
  // 自动获取前持久记下尝试；崩溃或响应丢失后也不自动重发。
  try { window.localStorage.setItem(failureKey(noteId), '1') }
  catch { if (!retry) return Promise.resolve({ state: 'failed', reason: 'cover_state_unavailable' }) }
  const work = noteRepository.cacheCover(noteId, retry).then(cover => {
    if (cover.state === 'failed') failed.set(noteId, cover)
    else failed.delete(noteId)
    rememberFailure(noteId, cover.state === 'failed')
    useNoteRepository.setState(state => ({ notes: state.notes[noteId]
      ? { ...state.notes, [noteId]: { ...state.notes[noteId], cover } } : state.notes }))
    return cover
  }).catch(() => {
    const cover: RepositoryCover = { state: 'failed', reason: 'cover_unavailable' }
    failed.set(noteId, cover)
    rememberFailure(noteId, true)
    return cover
  }).finally(() => pending.delete(noteId))
  pending.set(noteId, work)
  return work
}
export async function settleCovers() { await Promise.all([...pending.values()]) }
