import { createStore, get, set, keys, delMany } from 'idb-keyval'
import type { ReadingPosition } from '@/pages/HomePage/utils/readingPosition'
import { createTaskWriteQueue } from '../taskStore/persistence'
import { equalValue } from '../taskStore/equality'
import { getPersistenceStatus, persistenceErrorMessage, registerPersistenceRetry, updatePersistenceStatus } from '../persistenceStatus'
import { isProjectDesktop } from '@/utils/apiBase'
import { isNoteRepository, useNoteRepository } from '@/store/noteRepository'
import { serverAttachments } from '@/store/noteRepository/attachments'

export const readingKey = (taskId: string, kind: 'markdown' | 'transcript', version = '') =>
  JSON.stringify([taskId, kind, isNoteRepository ? version || useNoteRepository.getState().notes[taskId]?.head || '' : version])

interface Storage {
  get(key: string): Promise<ReadingPosition | undefined>
  set(key: string, value: ReadingPosition): Promise<unknown>
  keys(): Promise<IDBValidKey[]>
  remove(keys: IDBValidKey[]): Promise<unknown>
  invalidate?(taskId: string): void
}

export function createReadingRepository(storage: Storage, report = false) {
  const cache = new Map<string, ReadingPosition | null>()
  const deleted = new Set<string>()
  const dirty = new Map<string, { value: ReadingPosition; revision: number }>()
  const removals = new Map<string, number>()
  const failedReads = new Map<string, unknown>()
  const blockedSaves = new Map<string, ReadingPosition>()
  const epochs = new Map<string, number>()
  const recycling = new Map<string, { archived: boolean; buffered: Map<string, ReadingPosition> }>()
  const awaitingTrash = (settling: readonly string[] = []) => [...recycling].some(([id, value]) => !value.archived && !settling.includes(id))
  let revision = 0
  const writes = createTaskWriteQueue({ pauseOnError: true, onChange: report ? (write, error) =>
    updatePersistenceStatus('reading', { write: write === 'saved' && awaitingTrash() ? 'pending' : write,
      message: write === 'error' ? persistenceErrorMessage(error) : awaitingTrash() ? '回收状态待确认，阅读改动保留在当前会话' : '' }) : undefined })
  const taskOf = (key: string): string => JSON.parse(key)[0]
  const commit = async () => {
    // 只在开始写入时取批次；重复位置在排队前合并，删除标记防止迟到写入复活。
    const batch = [...dirty]
    const removed = [...removals]
    for (const [key, entry] of batch) {
      if (!deleted.has(taskOf(key))) await storage.set(key, entry.value)
      if (dirty.get(key)?.revision === entry.revision) dirty.delete(key)
    }
    for (const [taskId, expected] of removed) {
      const owned = (await storage.keys()).filter(key => typeof key === 'string' && taskOf(key) === taskId)
      if (owned.length) await storage.remove(owned)
      if (removals.get(taskId) === expected) removals.delete(taskId)
    }
  }
  const flushWrites = async () => {
    if (blockedSaves.size || (failedReads.size && (!isNoteRepository || !getPersistenceStatus().closing || dirty.size || removals.size)))
      throw failedReads.values().next().value ?? new Error('阅读改动尚未确认保存')
    await writes.flush()
  }
  const flush = async (settling: readonly string[] = []) => {
    await flushWrites()
    if (awaitingTrash(settling)) throw new Error('回收状态尚未确认，阅读改动仍保留；请先在回收站核对')
  }
  const invalidate = (taskId: string) => {
    epochs.set(taskId, (epochs.get(taskId) || 0) + 1)
    for (const key of cache.keys()) if (taskOf(key) === taskId) cache.delete(key)
    storage.invalidate?.(taskId)
  }
  const notifyTrash = () => {
    const stats = writes.stats()
    if (report && !stats.failed && !stats.running && !stats.pending && !failedReads.size && !blockedSaves.size)
      updatePersistenceStatus('reading', { write: awaitingTrash() ? 'pending' : 'saved', message: awaitingTrash() ? '回收状态待确认，阅读改动保留在当前会话' : '' })
  }
  const repository = {
    peek: (key: string) => cache.get(key),
    async load(key: string) {
      const epoch = epochs.get(taskOf(key)) || 0
      if (deleted.has(taskOf(key))) return null
      if (recycling.has(taskOf(key))) return cache.get(key) || null
      if (cache.has(key) && !failedReads.has(key)) return cache.get(key) || null
      try {
        const saved = await storage.get(key)
        if ((epochs.get(taskOf(key)) || 0) !== epoch) return cache.get(key) || null
        if (!cache.has(key) && saved != null && saved.schema !== 1) throw new Error('阅读位置格式异常，请重试读取。')
        failedReads.delete(key)
        if (report && !failedReads.size) updatePersistenceStatus('reading', { read: 'ready', message: '' })
        if (deleted.has(taskOf(key))) return null
        if (!cache.has(key)) cache.set(key, saved?.schema === 1 ? saved : null)
        return cache.get(key) || null
      } catch (error) {
        if ((epochs.get(taskOf(key)) || 0) !== epoch || deleted.has(taskOf(key)) || recycling.has(taskOf(key)))
          return cache.get(key) || null
        failedReads.set(key, error)
        if (report) updatePersistenceStatus('reading', { read: 'error', message: persistenceErrorMessage(error) })
        throw error
      }
    },
    save(key: string, value: ReadingPosition) {
      if (deleted.has(taskOf(key))) return Promise.resolve()
      const held = recycling.get(taskOf(key))
      if (held) {
        if (!held.archived) held.buffered.set(key, value)
        notifyTrash()
        return Promise.resolve()
      }
      if (failedReads.has(key)) {
        blockedSaves.set(key, value)
        if (report) updatePersistenceStatus('reading', { write: 'error', message: '阅读改动依赖的原记录尚未读取，未确认保存' })
        return Promise.reject(failedReads.get(key))
      }
      blockedSaves.delete(key)
      if (equalValue(cache.get(key), value)) return writes.flush()
      cache.set(key, value)
      dirty.set(key, { value, revision: ++revision })
      writes.enqueue(commit)
      return writes.flush()
    },
    removeTask(taskId: string) {
      epochs.set(taskId, (epochs.get(taskId) || 0) + 1)
      deleted.add(taskId)
      for (const key of dirty.keys()) if (taskOf(key) === taskId) dirty.delete(key)
      for (const key of failedReads.keys()) if (taskOf(key) === taskId) failedReads.delete(key)
      for (const key of blockedSaves.keys()) if (taskOf(key) === taskId) blockedSaves.delete(key)
      for (const key of cache.keys()) if (taskOf(key) === taskId) cache.delete(key)
      removals.set(taskId, ++revision)
      writes.enqueue(commit)
      return writes.flush()
    },
    async snapshotTask(taskId: string) {
      await flush()
      const owned = (await storage.keys()).filter((key): key is string => typeof key === 'string' && taskOf(key) === taskId)
      const rows = await Promise.all(owned.map(async key => ({ key, value: await repository.load(key) })))
      return rows.filter((row): row is { key: string; value: ReadingPosition } => row.value !== null)
    },
    async restoreTask(taskId: string, rows: { key: string; value: ReadingPosition }[]) {
      await writes.flush()
      if (rows.some(row => taskOf(row.key) !== taskId || row.value.schema !== 1)) throw new Error('阅读恢复身份不匹配')
      epochs.set(taskId, (epochs.get(taskId) || 0) + 1)
      deleted.delete(taskId)
      removals.delete(taskId)
      for (const row of rows) await repository.save(row.key, row.value)
      await flush()
    },
    flush,
    async prepareTrash(taskIds: readonly string[]) {
      if (!taskIds.length) return
      // 先取得已排队改动的保存确认；隔离之后的卸载回写不能再碰被回收身份。
      await flushWrites()
      for (const taskId of taskIds) if (!recycling.has(taskId)) {
        recycling.set(taskId, { archived: false, buffered: new Map() })
        invalidate(taskId)
      }
      notifyTrash()
    },
    confirmTrash(taskId: string) {
      const held = recycling.get(taskId) || { archived: true, buffered: new Map<string, ReadingPosition>() }
      held.archived = true
      held.buffered.clear()
      recycling.set(taskId, held)
      invalidate(taskId)
      notifyTrash()
    },
    async releaseTrash(taskId: string, replay = false) {
      const held = recycling.get(taskId)
      recycling.delete(taskId)
      invalidate(taskId)
      // 只有服务端明确仍为活动项／取消回收，才补存隔离期间暂存的位置。
      if (replay && held && !held.archived)
        for (const [key, value] of held.buffered) await repository.save(key, value)
      notifyTrash()
    },
    async retry() {
      for (const key of [...failedReads.keys()]) await repository.load(key)
      for (const [key, value] of [...blockedSaves]) await repository.save(key, value)
      await writes.retry()
      await flush()
      if (report && !failedReads.size) updatePersistenceStatus('reading', { read: 'ready', message: '' })
    },
  }
  return repository
}

/** 独立数据库，不触碰 task-storage，也不在模块导入时打开数据库。 */
let database: ReturnType<typeof createStore> | undefined
const db = () => database || (database = createStore(isProjectDesktop ? 'bilinote-project-reading-positions' : 'bilinote-reading-positions', 'positions'))
const serverReading: Storage = {
  async get(key) {
    const [noteId, kind, revisionId] = JSON.parse(key) as [string, 'markdown' | 'transcript', string]
    return await serverAttachments.read('reading', noteId, revisionId, kind) as ReadingPosition | undefined
  },
  async set(key, value) {
    const [noteId, kind, revisionId] = JSON.parse(key) as [string, 'markdown' | 'transcript', string]
    const saved = await useNoteRepository.getState().save('reading:' + key,
      () => serverAttachments.write('reading', noteId, revisionId, kind, value))
    if (!saved) throw new Error('阅读位置保存待确认，请重试保存。')
  },
  // 新格式回收不删除附属记录，后端事务统一维护保留与恢复。
  keys: async () => [], remove: async () => {},
  invalidate: taskId => serverAttachments.invalidate('reading', taskId),
}
export const readingPositions = createReadingRepository(isNoteRepository ? serverReading : {
  get: key => get(key, db()),
  set: (key, value) => set(key, value, db()),
  keys: () => keys(db()),
  remove: owned => delMany(owned, db()),
}, true)
registerPersistenceRetry('reading', () => readingPositions.retry())

const flushers = new Set<() => void | Promise<unknown>>()
export function registerReadingFlush(flush: () => void | Promise<unknown>) {
  flushers.add(flush)
  return () => {
    flushers.delete(flush)
  }
}
export async function flushReadingPositions(settling: readonly string[] = []) {
  await Promise.all([...flushers].map(flush => flush()))
  await readingPositions.flush(settling)
}
