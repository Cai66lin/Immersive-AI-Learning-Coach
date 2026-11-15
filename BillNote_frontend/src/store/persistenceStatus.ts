/** 保存状态独立于正文仓库，避免错误提示本身再次触发整历史保存。 */
import { isNoteRepository, useNoteRepository } from '@/store/noteRepository'
export type PersistenceArea = 'history' | 'reading' | 'chat'
export interface PersistenceDomain {
  read: 'ready' | 'loading' | 'error'
  write: 'saved' | 'pending' | 'writing' | 'error'
  message: string
}
const ready: PersistenceDomain = { read: 'ready', write: 'saved', message: '' }
let snapshot = { history: { ...ready }, reading: { ...ready }, chat: { ...ready }, closing: false }
const listeners = new Set<() => void>()
const retries = new Map<PersistenceArea, () => Promise<void>>()
export const getPersistenceStatus = () => snapshot
export const subscribePersistenceStatus = (listener: () => void) => {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}
export function updatePersistenceStatus(area: PersistenceArea, patch: Partial<PersistenceDomain>) {
  const next = { ...snapshot[area], ...patch }
  if (Object.keys(next).every(key => next[key as keyof PersistenceDomain] === snapshot[area][key as keyof PersistenceDomain])) return
  snapshot = { ...snapshot, [area]: next }
  for (const listener of listeners) listener()
}
export function setClosingPreparation(closing: boolean) {
  if (snapshot.closing === closing) return
  snapshot = { ...snapshot, closing }
  for (const listener of listeners) listener()
}
export function persistenceBlocked() {
  const repository = useNoteRepository.getState()
  return (isNoteRepository && (repository.phase !== 'ready' || Object.keys(repository.failedWrites).length > 0)) ||
    snapshot.closing || Object.values({ history: snapshot.history, reading: snapshot.reading, chat: snapshot.chat })
    .some(domain => domain.read !== 'ready' || domain.write === 'error')
}
export function assertPersistenceWritable() {
  if (persistenceBlocked()) throw new Error(snapshot.closing ? '正在准备退出，请先取消退出' : '存储尚未就绪，请重试保存。')
}
export function registerPersistenceRetry(area: PersistenceArea, retry: () => Promise<void>) {
  retries.set(area, retry)
}
export async function retryPersistence() {
  for (const [area, retry] of retries) {
    const domain = snapshot[area]
    if (domain.read === 'error' || domain.write === 'error') await retry()
  }
}
export const persistenceErrorMessage = (error: unknown) => error instanceof SyntaxError
  ? '本地资料格式异常，请检查存储状态。'
  : error instanceof Error ? error.message : String(error)
