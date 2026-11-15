import type { Task } from '@/store/taskStore'

/** 暂停中仍等安全阶段结束；稳定暂停／中断停止定时查询。 */
export function shouldPollTask(task: Pick<Task, 'status' | 'queue' | 'repair'>) {
  const control = task.queue?.control_state
  if (control === 'pausing' || task.status === 'PAUSING') return true
  if (['paused', 'interrupted', 'cancelled'].includes(control || '') || ['PAUSED', 'INTERRUPTED', 'CANCELLED'].includes(task.status)) return false
  if (task.status === 'SUCCESS') return !!task.repair && ['queued', 'running'].includes(task.repair.state)
  return !['FAILED', 'FAILD'].includes(task.status)
}
