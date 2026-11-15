import request from '@/utils/request'
import toast from 'react-hot-toast'
import { assertPersistenceWritable } from '@/store/persistenceStatus'
import type { TaskStatus, Completion, Repair, Transcript, AudioMeta } from '@/store/taskStore'
import type {
  TaskQueueState,
  TaskControlAction,
  TaskControlTarget,
  TaskControlBatchResult,
  TaskControlSnapshot,
} from './taskControlTypes'

interface SubmittedTask {
  task_id: string
  generation: number
  run_id?: string
  queue?: TaskQueueState
}
export interface UncertainRestartConfirmation {
  run_id: string
  operation_id: string
  confirmed: true
}
interface TaskStatusResponse {
  status: TaskStatus
  message?: string
  generation?: number
  result_revision?: number
  queue?: TaskQueueState
  repair?: Repair | null
  completion?: Completion | null
  result?: { markdown: string; transcript: Transcript; audio_meta: AudioMeta }
}
export interface TaskStateSnapshot {
  task_id: string
  generation: number
  status: TaskStatus
  message?: string
  uncertain?: boolean
  queue: TaskQueueState | null
  result_token: string | null
}
export const getTaskStateSnapshots = (tasks: TaskControlTarget[], signal?: AbortSignal) =>
  request.post<unknown, { results: TaskStateSnapshot[] }>('/tasks/state_snapshot', { tasks },
    { suppressToast: true, timeout: 15000, signal })

export const generateNote = async (data: {
  video_url: string
  platform: string
  quality: string
  model_name: string
  provider_id: string
  task_id?: string
  format?: Array<string>
  style?: string
  extras?: string
  video_understanding?: boolean
  archive_media?: boolean
  video_interval?: number
  grid_size?: Array<number>
  restart_confirmation?: UncertainRestartConfirmation
}) => {
  try {
    assertPersistenceWritable()
    console.log('generateNote', data)
    const response = await request.post<unknown, SubmittedTask>('/generate_note', data)
    toast.success('笔记生成任务已提交！')

    console.log('res', response)
    // 成功提示

    return response
  } catch (e: any) {
    console.error('❌ 请求出错', e)

    // 错误提示
    // toast.error('笔记生成失败，请稍后重试')

    throw e // 抛出错误以便调用方处理
  }
}

export const delete_task = async (
  {
    task_id,
    video_id,
    platform,
    generation,
  }: { task_id: string; video_id?: string; platform?: string; generation?: number },
  silent = false
) => {
  try {
    assertPersistenceWritable()
    const data = {
      task_id,
      video_id,
      platform,
      generation,
    }
    const res = await request.post('/delete_task', data, { suppressToast: silent })

    if (!silent) toast.success('任务已成功删除')
    return res
  } catch (e) {
    if (!silent) toast.error('请求异常，删除任务失败')
    console.error('❌ 删除任务失败:', e)
    throw e
  }
}

export const get_task_status = async (task_id: string, signal?: AbortSignal) => {
  try {
    // 成功提示

    return await request.get<unknown, TaskStatusResponse>('/task_status/' + task_id, {
      suppressToast: true,
      timeout: 15000, signal,
    })
  } catch (e) {
    // 大批量/排队高峰时瞬时请求失败很常见，不再当“任务失败”弹 toast（避免误报刷屏）；
    // 真正的失败以后端状态 FAILED 为准，由轮询层处理。
    console.error('❌ 查询任务状态请求出错', e)

    throw e // 抛出错误以便调用方处理
  }
}

export const repairScreenshots = async (task_id: string) => {
  assertPersistenceWritable()
  return await request.post<unknown, { task_id: string; repair: Repair }>('/repair_screenshots', {
    task_id,
  })
}

export const getTaskControlSnapshots = async (tasks: TaskControlTarget[]) =>
  await request.post<unknown, { results: TaskControlSnapshot[] }>(
    '/tasks/control_snapshot',
    { tasks: tasks.map(({ task_id, generation }) => ({ task_id, generation })) },
    { suppressToast: true, timeout: 30000 }
  )

export const controlTasks = async (action: TaskControlAction, tasks: TaskControlTarget[]) => {
  if (action !== 'pause') assertPersistenceWritable()
  const result = await request.post<unknown, TaskControlBatchResult>(
    '/tasks/control',
    { action, tasks: tasks.map(({ task_id, generation }) => ({ task_id, generation })) },
    { suppressToast: true, timeout: 30000 }
  )
  window.dispatchEvent(new Event('bilinote-task-control-changed'))
  return result
}
