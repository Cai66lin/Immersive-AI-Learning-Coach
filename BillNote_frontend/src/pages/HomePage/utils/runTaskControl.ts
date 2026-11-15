import type {
  TaskControlAction,
  TaskControlItemResult,
  TaskControlSnapshot,
  TaskControlTarget,
} from '@/services/taskControlTypes'

export interface HistoryActionTarget extends TaskControlTarget {
  name: string
  queue?: TaskControlSnapshot['queue']
  issue?: string
  changedFrom?: number
  hidden?: boolean
}

type SnapshotReader = (targets: TaskControlTarget[]) => Promise<TaskControlSnapshot[]>
type Controller = (
  action: TaskControlAction,
  targets: TaskControlTarget[]
) => Promise<TaskControlItemResult[]>
type Progress = (done: number, total: number) => void
const BATCH_SIZE = 32
const errorText = (error: unknown) => (error instanceof Error ? error.message : String(error))

/** 轻量批量读回真实代次；正常预检不自动接受本地已知代次的变化。 */
export async function prepareActionTargets(
  targets: HistoryActionTarget[],
  read: SnapshotReader,
  progress?: Progress,
  refresh = false
) {
  const prepared: HistoryActionTarget[] = []
  for (let offset = 0; offset < targets.length; offset += BATCH_SIZE) {
    const batch = targets.slice(offset, offset + BATCH_SIZE)
    try {
      const rows = await read(batch)
      const byId = new Map(rows.map(row => [row.task_id, row]))
      for (const target of batch) {
        const row = byId.get(target.task_id)
        if (!row || !Number.isSafeInteger(row.generation) || Number(row.generation) < 0) {
          prepared.push({ ...target, issue: '任务状态待确认，请刷新后重试。' })
        } else if (!refresh && target.generation && target.generation !== row.generation) {
          prepared.push({ ...target, issue: '生成代次已变化，请刷新并重新确认此任务' })
        } else {
          prepared.push({
            ...target,
            generation: row.generation,
            queue: row.queue,
            issue: undefined,
            changedFrom:
              target.generation && target.generation !== row.generation
                ? target.generation
                : undefined,
          })
        }
      }
    } catch (error) {
      prepared.push(
        ...batch.map(target => ({ ...target, issue: `任务核对失败：${errorText(error)}` }))
      )
    }
    progress?.(prepared.length, targets.length)
  }
  return prepared
}

/** 等全部批次完成后反馈；缺少取消确认时绝不移除前端历史。 */
export async function performTaskControl(
  action: TaskControlAction,
  targets: HistoryActionTarget[],
  control: Controller,
  progress?: Progress
) {
  const results: TaskControlItemResult[] = []
  for (let offset = 0; offset < targets.length; offset += BATCH_SIZE) {
    const batch = targets.slice(offset, offset + BATCH_SIZE)
    const valid = batch.filter(target => !target.issue)
    let rows: TaskControlItemResult[] = []
    let requestError: unknown
    if (valid.length) {
      try {
        rows = await control(action, valid)
      } catch (error) {
        requestError = error
      }
    }
    const byId = new Map(rows.map(row => [row.task_id, row]))
    for (const target of batch) {
      const row = byId.get(target.task_id)
      if (target.issue || requestError || !row) {
        results.push({
          task_id: target.task_id,
          generation: target.generation,
          status: 'failed',
          message:
            target.issue ||
            (requestError ? errorText(requestError) : '后台没有返回此目标的操作确认'),
        })
      } else if (
        row.generation !== target.generation ||
        (action === 'cancel' && row.status === 'success' && !row.queue?.cancelled)
      ) {
        results.push({
          task_id: target.task_id,
          generation: target.generation,
          status: 'failed',
          message: '任务状态已变化，请刷新后重新确认。',
        })
      } else results.push(row)
    }
    progress?.(results.length, targets.length)
  }
  return results
}

export function failedActionTargets(
  targets: HistoryActionTarget[],
  results: TaskControlItemResult[]
) {
  const failed = new Set(results.filter(row => row.status === 'failed').map(row => row.task_id))
  return targets.filter(target => failed.has(target.task_id))
}
