export const TASK_SYNC_BATCH_LIMIT = 20
export const TASK_SYNC_BATCH_DELAY_MS = 500

type Timer = ReturnType<typeof setTimeout>
type Options = {
  schedule?: (callback: () => void, delay: number) => Timer
  cancel?: (timer: Timer) => void
  onError?: (error: unknown) => void
}

/** 仅积攒当前小批；首项定时不续期，提交故障显式传播，不自动重试。 */
export function createTaskSyncBatch<T>(commit: (rows: readonly T[]) => void, options: Options = {}) {
  const schedule = options.schedule ?? setTimeout
  const cancel = options.cancel ?? clearTimeout
  let timer: Timer | undefined
  let pending: T[] = []
  let closed = false
  let committing = false
  let failed = false
  let failure: unknown
  const clear = () => { if (timer !== undefined) { cancel(timer); timer = undefined } }
  const flush = () => {
    clear()
    if (failed) throw failure
    if (closed || !pending.length) return false
    if (committing) throw new Error('同步批次不能重入提交')
    committing = true
    try {
      commit(pending)
      pending = []
      return true
    } catch (error) {
      failed = true
      failure = error
      throw error
    } finally { committing = false }
  }
  return {
    add(value: T) {
      if (closed) throw new Error('同步批次已经失效')
      if (failed) throw failure
      if (committing) throw new Error('同步批次不能重入积攒')
      pending.push(value)
      if (pending.length >= TASK_SYNC_BATCH_LIMIT) return flush()
      if (timer === undefined) timer = schedule(() => {
        timer = undefined
        try { flush() } catch (error) { options.onError?.(error) }
      }, TASK_SYNC_BATCH_DELAY_MS)
      return false
    },
    flush,
    dispose() {
      try { flush() } finally { closed = true; clear() }
    },
    size: () => pending.length,
  }
}

/** 数量阈值在网络微任务中触发时，也给浏览器一次处理输入的机会。 */
export const yieldTaskSyncTurn = () => new Promise<void>(resolve => setTimeout(resolve, 0))
