import { useEffect } from 'react'
import { useTaskStore } from '@/store/taskStore'
import { get_task_status, getTaskStateSnapshots } from '@/services/note.ts'
import { shouldPollTask } from '@/pages/HomePage/utils/taskSync'
import { registerTaskReconciler } from '@/services/taskSyncCoordinator'
import { getPersistenceStatus } from '@/store/persistenceStatus'
import { createTaskSyncBatch, yieldTaskSyncTurn } from '@/services/taskSyncBatch'
import { isTaskActionLocked } from '@/pages/HomePage/utils/taskControl'
import type { TaskContentPatch, TaskSyncPatch } from '@/store/taskStore/taskPatch'
import type { Task } from '@/store/taskStore'
import toast from 'react-hot-toast'
import { isNoteRepository, useNoteRepository } from '@/store/noteRepository'
import { reconcileRepositoryForClose } from '@/store/noteRepository/close'

export const useTaskPolling = (interval = 3000, ready = true) => {
  useEffect(() => {
    if (!ready) return
    if (isNoteRepository) {
      let disposed = false
      const synchronize = async () => {
        if (disposed) return
        if (!await useNoteRepository.getState().refresh()) throw new Error('统一笔记仓库尚未完成同步')
      }
      const inspect = () => { if (!getPersistenceStatus().closing) void synchronize().catch(() => {}) }
      const off = registerTaskReconciler(reconcileRepositoryForClose)
      const timer = window.setInterval(inspect, interval)
      window.addEventListener('focus', inspect)
      window.addEventListener('bilinote-task-control-changed', inspect)
      inspect()
      return () => {
        disposed = true
        window.clearInterval(timer)
        window.removeEventListener('focus', inspect)
        window.removeEventListener('bilinote-task-control-changed', inspect)
        off()
      }
    }
    let disposed = false
    let busy = false
    let requested = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let eventTimer: ReturnType<typeof setTimeout> | undefined
    let offReady: (() => void) | undefined
    const controller = new AbortController()
    let ongoing: Promise<void> = Promise.resolve()
    let activeBatch: ReturnType<typeof createTaskSyncBatch<TaskSyncPatch>> | undefined
    const announce = (previous: Task, current: Task) => {
      if (previous.status === 'SUCCESS' || current.status !== 'SUCCESS' || previous === current) return
      if (current.completion?.status === 'partial') toast('文字已生成，图片尚未完整，已排队补图')
      else toast.success('笔记生成成功')
    }
    const runPoll = async (all = false, strict = false) => {
      if (disposed) return
      if (busy) { requested ||= all; return }
      clearTimeout(timer)
      busy = true
      let synchronizationError: unknown
      const batch = all ? createTaskSyncBatch<TaskSyncPatch>(patches => {
        const before = new Map(useTaskStore.getState().tasks.map(task => [task.id, task]))
        useTaskStore.getState().updateTaskContents(patches)
        const after = new Map(useTaskStore.getState().tasks.map(task => [task.id, task]))
        for (const { id, expected, data } of patches) {
          const previous = before.get(id)
          const current = after.get(id)
          if (previous === expected && current && !isTaskActionLocked(id) &&
              typeof data.markdown === 'string' && current.resultToken !== data.resultToken) {
            synchronizationError ||= new Error('完整结果尚未通过版本核对，未签收结果标记')
          }
          if (previous && current) announce(previous, current)
        }
      }, { onError: error => { synchronizationError ||= error } }) : undefined
      activeBatch = batch
      const submit = async (expected: Task, data: TaskContentPatch) => {
        if (disposed) return
        if (batch) {
          if (batch.add({ id: expected.id, expected, data })) await yieldTaskSyncTurn()
        } else {
          useTaskStore.getState().updateTaskContent(expected.id, data)
          const current = useTaskStore.getState().tasks.find(task => task.id === expected.id)
          if (current) announce(expected, current)
        }
      }
      try {
        const tasks = useTaskStore.getState().tasks.filter(task => all || shouldPollTask(task))
        // 必须使用请求发出前的引用，覆盖整个在途期间的手动控制竞争。
        const expectedTasks = new Map(tasks.map(task => [task.id, task]))
        for (let offset = 0; offset < tasks.length && !disposed; offset += 100) {
          try {
            const rows = await getTaskStateSnapshots(tasks.slice(offset, offset + 100).map(task => ({ task_id: task.id, generation: task.generation })), controller.signal)
            for (const row of rows.results) {
              try {
              let current = useTaskStore.getState().tasks.find(task => task.id === row.task_id)
              if (disposed || !current || (current.generation && row.generation < current.generation)) continue
              const expected = all ? expectedTasks.get(row.task_id) : current
              if (!expected || (all && (current !== expected || isTaskActionLocked(row.task_id)))) continue
              const data = { status: row.status, queue: row.queue ?? undefined,
                repair: row.queue?.repair, message: row.message, generation: row.generation }
              if (row.status !== 'SUCCESS' || (current.status === 'SUCCESS' && current.resultToken === row.result_token)) {
                await submit(expected, data)
                continue
              }
              const res = await get_task_status(row.task_id, controller.signal)
              current = useTaskStore.getState().tasks.find(task => task.id === row.task_id)
              if (disposed || !current || (current.generation && res.generation && res.generation < current.generation)) continue
              if (res.status === 'SUCCESS' && res.result) {
                await submit(expected, { status: res.status,
                  queue: res.queue, repair: res.repair, message: res.message,
                  markdown: res.result.markdown, transcript: res.result.transcript, audioMeta: res.result.audio_meta,
                  completion: res.completion, generation: res.generation, resultRevision: res.result_revision,
                  resultToken: row.result_token })
              } else await submit(expected, { status: res.status, message: res.message, queue: res.queue })
              } catch (error) {
                synchronizationError ||= error
                if (!disposed) console.warn('单篇结果暂未同步', row.task_id)
              }
            }
          } catch (error) {
            synchronizationError ||= error
            // 网络瞬时错误不等于生成失败，留待下一次状态同步。
            if (!disposed) console.warn('任务状态暂未同步', error)
          }
        }
      } finally {
        try { batch?.dispose() } catch (error) {
          synchronizationError ||= error
          if (!disposed) console.warn('全量同步仍有结果未提交，保留后续核对机会')
        }
        if (activeBatch === batch) activeBatch = undefined
        busy = false
        if (!disposed && requested) { requested = false; void poll(true) }
        else if (!disposed && !getPersistenceStatus().closing && useTaskStore.getState().tasks.some(shouldPollTask)) timer = setTimeout(() => void poll(), interval)
      }
      if (!strict && synchronizationError && !disposed) console.warn('部分结果尚未完整同步，保留后续核对机会')
      if (strict && synchronizationError) throw new Error('退出前任务状态未完成全部核对，请重试或取消退出')
    }
    const poll = (all = false, strict = false): Promise<void> => {
      if (busy) { requested ||= all; return ongoing }
      if (!all && getPersistenceStatus().closing) return Promise.resolve()
      ongoing = runPoll(all, strict)
      return ongoing
    }
    const offReconciler = registerTaskReconciler(async () => {
      activeBatch?.flush()
      await ongoing
      while (busy) await ongoing
      await poll(true, true)
      while (busy) await ongoing
      activeBatch?.flush()
    })
    const reconcile = () => {
      if (getPersistenceStatus().closing || disposed) return
      clearTimeout(eventTimer)
      eventTimer = setTimeout(() => void poll(true), 50)
    }
    const onVisibility = () => { if (!document.hidden) reconcile() }
    const offHydration = useTaskStore.persist.onFinishHydration(reconcile)
    const offStore = useTaskStore.subscribe((state, previous) => {
      if (state.tasks.some(task => shouldPollTask(task) && !previous.tasks.some(old => old.id === task.id && old.generation === task.generation && shouldPollTask(old)))) void poll()
    })
    window.addEventListener('focus', reconcile)
    window.addEventListener('bilinote-backend-reconnected', reconcile)
    window.addEventListener('bilinote-task-control-changed', reconcile)
    document.addEventListener('visibilitychange', onVisibility)
    if ('__TAURI_INTERNALS__' in window) void import('@tauri-apps/api/event').then(async ({ listen }) => {
      const off = await listen('backend-ready', reconcile)
      if (disposed) off()
      else offReady = off
    }).catch(error => console.warn('后端重连事件暂未订阅，仍可通过窗口激活核对：', error))
    void poll(true)
    return () => {
      // 先处理已接收且仍适用的结果，再令上下文失效并中止在途请求。
      try { activeBatch?.dispose() } catch { console.warn('同步结束时仍有结果未提交') }
      disposed = true
      clearTimeout(timer)
      clearTimeout(eventTimer)
      offReady?.()
      controller.abort()
      offStore(); offHydration(); offReconciler()
      window.removeEventListener('focus', reconcile)
      window.removeEventListener('bilinote-backend-reconnected', reconcile)
      window.removeEventListener('bilinote-task-control-changed', reconcile)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [interval, ready])
}
