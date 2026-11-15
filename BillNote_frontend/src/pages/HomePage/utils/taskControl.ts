import type { Task, TaskStatus } from '@/store/taskStore'
import type {
  TaskControlAction,
  TaskControlItemResult,
  TaskQueueState,
} from '@/services/taskControlTypes'

/** 只有来源记录，没有当前运行或队列，不能把来源状态当作后台活动。 */
export function isSourceOnlyTask(task: Task): boolean {
  return !!task.repository?.source && !task.repository.runId && !task.queue
}

/** 新生成仍须服从真实运行、排队及收费结果不确定的门禁。 */
export function hasActiveGeneration(task: Task | null | undefined): boolean {
  if (!task) return false
  if (task.repository) {
    if (task.repository.uncertain) return true
    if (['queued', 'running', 'pausing'].includes(task.queue?.state || '') || task.queue?.control_state === 'pausing') return true
    if (isSourceOnlyTask(task) && task.status === 'PENDING') return false
  }
  return !['SUCCESS', 'FAILED', 'FAILD', 'PAUSED', 'INTERRUPTED', 'CANCELLED'].includes(task.status)
}

/** 仅已确认停下的不确定运行可打开新一代确认，普通继续仍受原门禁保护。 */
export function canRestartUncertain(task: Task | null | undefined): boolean {
  return !!task?.repository?.uncertain && !!task.repository.runId &&
    ['PAUSED', 'FAILED', 'FAILD', 'INTERRUPTED', 'CANCELLED'].includes(task.status) &&
    !['running', 'pausing'].includes(task.queue?.state || '') && task.queue?.control_state !== 'pausing'
}

export function canControlTask(task: Task, action: TaskControlAction): boolean {
  if (task.repository?.source && !task.repository.runId) return false
  if (action === 'cancel') return true
  const queue = task.queue
  if (queue?.cancelled || task.status === 'CANCELLED') return false
  if (action === 'pause' && queue?.can_pause !== undefined) return queue.can_pause
  if (action === 'resume' && queue?.can_resume !== undefined) return queue.can_resume
  if (action === 'resume') return !!queue?.task_paused || task.status === 'INTERRUPTED'
  return !['SUCCESS', 'FAILED', 'FAILD', 'INTERRUPTED'].includes(task.status) && !queue?.task_paused
}

/** 正文未读回前不能仅因控制快照完成就终止结果轮询。 */
export function statusAfterControl(task: Task, queue: TaskQueueState): TaskStatus {
  if (queue.cancelled) return 'CANCELLED'
  if (queue.state === 'succeeded') return task.status === 'SUCCESS' ? 'SUCCESS' : 'RUNNING'
  if (queue.state === 'interrupted') return 'INTERRUPTED'
  if (queue.state === 'failed') return 'FAILED'
  if (queue.control_state === 'pausing') return 'PAUSING'
  if (queue.control_state === 'paused') return 'PAUSED'
  if (queue.state === 'queued') return 'PENDING'
  if (['PAUSED', 'PAUSING', 'INTERRUPTED'].includes(task.status)) return 'RUNNING'
  return task.status
}

export function operationCounts(results: TaskControlItemResult[]) {
  return {
    success: results.filter(row => row.status === 'success').length,
    failed: results.filter(row => row.status === 'failed').length,
    skipped: results.filter(row => row.status === 'skipped').length,
  }
}

const taskLocks = new Set<string>()
export function isTaskActionLocked(id: string) {
  return taskLocks.has(id)
}
export function lockTaskActions(ids: string[]): (() => void) | null {
  const unique = [...new Set(ids)]
  if (unique.some(id => taskLocks.has(id))) return null
  unique.forEach(id => taskLocks.add(id))
  let released = false
  return () => {
    if (released) return
    released = true
    unique.forEach(id => taskLocks.delete(id))
  }
}
