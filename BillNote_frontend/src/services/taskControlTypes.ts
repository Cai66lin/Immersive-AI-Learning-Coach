/** 只包含公开控制元数据，不传输恢复请求、正文或凭据。 */
export interface TaskQueueState {
  generation?: number
  state?: string
  control_state?: string | null
  active_kind?: string
  phase?: string
  cancelled?: boolean
  paused?: boolean
  task_paused?: boolean
  manual_paused?: boolean
  environment_paused?: boolean
  reason?: { kind?: string; message: string } | null
  pause_reasons?: Array<{ kind?: string; message: string }>
  can_pause?: boolean
  can_resume?: boolean
  repair?: { state: string; automatic_attempts: number; manual: boolean; message: string } | null
}

export type TaskControlAction = 'pause' | 'resume' | 'cancel'
export interface TaskControlTarget {
  task_id: string
  generation?: number
}
export interface TaskControlItemResult extends TaskControlTarget {
  status: 'success' | 'failed' | 'skipped'
  message: string
  queue?: TaskQueueState | null
}
export interface TaskControlBatchResult {
  action: TaskControlAction
  total: number
  counts: Record<'success' | 'failed' | 'skipped', number>
  results: TaskControlItemResult[]
}
export interface TaskControlSnapshot extends TaskControlTarget {
  queue: TaskQueueState | null
}
