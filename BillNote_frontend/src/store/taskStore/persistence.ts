import { get, set, del, createStore } from 'idb-keyval'
import { isProjectDesktop } from '@/utils/apiBase'
import { isNoteRepository, useNoteRepository } from '@/store/noteRepository'
import { serverGroups } from '@/store/noteRepository/groups'
import type { PersistStorage, StorageValue } from 'zustand/middleware'
import { getPersistenceStatus, persistenceErrorMessage, updatePersistenceStatus } from '../persistenceStatus'

/** 单份在写＋单份待写；仅显式确认登记水位等待者，不逐次保留历史承诺。 */
export function createTaskWriteQueue(options: {
  pauseOnError?: boolean
  onChange?: (state: 'pending' | 'writing' | 'saved' | 'error', error?: unknown) => void
} = {}) {
  type Job = { sequence: number; write: () => Promise<unknown> }
  let sequence = 0
  let committed = 0
  let running: Job | undefined
  let pending: Job | undefined
  let failure: unknown
  let failed = false
  let cycle: { promise: Promise<void>; resolve: () => void; reject: (error: unknown) => void } | undefined
  const waiters = new Set<{ target: number; resolve: () => void; reject: (error: unknown) => void }>()
  const newCycle = () => {
    let resolve!: () => void
    let reject!: (error: unknown) => void
    const promise = new Promise<void>((yes, no) => { resolve = yes; reject = no })
    // 后台状态提交没有等待者，但显式确认仍能收到同一失败。
    void promise.catch(() => {})
    cycle = { promise, resolve, reject }
  }
  const start = () => {
    if (running || !pending || failed) return
    const job = pending
    pending = undefined
    running = job
    options.onChange?.('writing')
    void Promise.resolve().then(job.write).then(() => {
      committed = job.sequence
      running = undefined
      for (const waiter of waiters) if (waiter.target <= committed) {
        waiters.delete(waiter)
        waiter.resolve()
      }
      if (pending) start()
      else {
        const completed = cycle
        cycle = undefined
        options.onChange?.('saved')
        completed?.resolve()
      }
    }, error => {
      running = undefined
      pending ||= job
      failed = true
      failure = error
      const rejected = cycle
      cycle = undefined
      for (const waiter of waiters) waiter.reject(error)
      waiters.clear()
      options.onChange?.('error', error)
      rejected?.reject(error)
    })
  }
  const flush = () => {
    if (failed) return Promise.reject(failure)
    if (committed >= sequence) return Promise.resolve()
    const target = sequence
    return new Promise<void>((resolve, reject) => waiters.add({ target, resolve, reject }))
  }
  return {
    enqueue(write: () => Promise<unknown>) {
      pending = { sequence: ++sequence, write }
      if (failed && !options.pauseOnError) { failed = false; failure = undefined }
      if (!cycle && !failed) newCycle()
      if (!failed) { options.onChange?.('pending'); start() }
      if (failed) {
        const rejected = Promise.reject(failure)
        void rejected.catch(() => {})
        return rejected
      }
      return cycle?.promise ?? Promise.resolve()
    },
    flush,
    settled: () => cycle?.promise.catch(() => {}) ?? Promise.resolve(),
    retry() {
      if (failed) { failed = false; failure = undefined }
      if (pending && !cycle) newCycle()
      start()
      return flush()
    },
    stats: () => ({ running: running ? 1 : 0, pending: pending ? 1 : 0, sequence, committed, failed }),
  }
}

const sameState = <S extends object>(a: S | undefined, b: S) => !!a &&
  Object.keys(a).length === Object.keys(b).length &&
  Object.keys(b).every(key => Object.is(a[key as keyof S], b[key as keyof S]))

/** 保持原JSON格式，但延迟到真正写入时才序列化已合并的状态。 */
export function createTaskStorage<S extends object>(storage: {
  read: (name: string) => Promise<string | null | undefined>
  write: (name: string, text: string) => Promise<unknown>
  remove: (name: string) => Promise<unknown>
}, report = false) {
  let loaded = false
  let readError: unknown
  let previous: StorageValue<S> | undefined
  const queue = createTaskWriteQueue({ pauseOnError: true, onChange: report ? (write, error) =>
    updatePersistenceStatus('history', { write, message: write === 'error' ? persistenceErrorMessage(error) : '' }) : undefined })
  const adapter: PersistStorage<S> = {
    async getItem(name) {
      if (loaded && queue.stats().failed) throw new Error('历史改动尚未保存，请重试保存。')
      if (report) updatePersistenceStatus('history', { read: 'loading' })
      try {
        await queue.settled()
        const raw = await storage.read(name)
        const value: StorageValue<S> | null = raw == null ? null : JSON.parse(raw)
        if (value !== null && (!value || typeof value !== 'object' || !value.state || typeof value.state !== 'object' || Array.isArray(value.state))) throw new Error('历史记录格式异常，请检查存储状态。')
        previous = value ?? undefined
        loaded = true
        readError = undefined
        if (report) updatePersistenceStatus('history', { read: 'ready', message: '' })
        return value
      } catch (error) {
        loaded = false
        readError = error
        if (report) updatePersistenceStatus('history', { read: 'error', message: persistenceErrorMessage(error) })
        throw error
      }
    },
    setItem(name, value) {
      if (!loaded || (previous && previous.version === value.version && sameState(previous.state, value.state))) return
      previous = value
      queue.enqueue(() => storage.write(name, JSON.stringify(value)))
    },
    removeItem(name) {
      if (!loaded) return
      previous = undefined
      queue.enqueue(() => storage.remove(name))
    },
  }
  const requireLoaded = () => { if (!loaded) throw readError ?? new Error('历史尚未读取，不能确认保存') }
  return { adapter, queue,
    flush: async () => { requireLoaded(); await queue.flush() },
    retry: async () => { requireLoaded(); await queue.retry() },
  }
}

// 泛型状态在store接入处约束，此处不引入运行时循环依赖。
const projectStore = isProjectDesktop && !isNoteRepository ? createStore('bilinote-project-history', 'history') : undefined
export const taskPersistence = createTaskStorage<Record<string, unknown>>({
  read: name => get<string>(name, projectStore), write: (name, value) => set(name, value, projectStore), remove: name => del(name, projectStore),
}, true)
const requireRepositorySaved = async () => {
  await serverGroups.flush()
  const repository = useNoteRepository.getState()
  if ((!getPersistenceStatus().closing && repository.phase !== 'ready') || !repository.settled())
    throw new Error('笔记保存待确认，请重试保存。')
}
/** 新格式中的Zustand仅为视图缓存，不读取、覆盖或删除旧浏览器历史。 */
export const taskStorage = isNoteRepository ? {
  getItem: async () => null, setItem: () => {}, removeItem: () => {},
} : taskPersistence.adapter
export const flushTaskPersistence = isNoteRepository ? requireRepositorySaved : taskPersistence.flush
export const retryTaskPersistence = isNoteRepository ? async () => {
  await serverGroups.retry()
  if (useNoteRepository.getState().phase !== 'ready') await useNoteRepository.getState().refresh()
  await requireRepositorySaved()
} : taskPersistence.retry
export const settleTaskPersistence = taskPersistence.queue.settled
/** 保留旧调用入口供既有控制回归使用，生产保存使用未序列化适配器。 */
export const saveTaskStorage = (name: string, value: string) => isNoteRepository
  ? Promise.reject(new Error('请通过笔记库保存历史记录。'))
  : taskPersistence.queue.enqueue(() => set(name, value, projectStore))
export const removeTaskStorage = (name: string) => taskStorage.removeItem(name)
