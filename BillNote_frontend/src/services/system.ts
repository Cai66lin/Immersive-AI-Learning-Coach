import request from '@/utils/request'

export interface SysHealth {
  backend: 'ok' | 'error'
  ffmpeg: 'ok' | 'missing' | 'error' | 'checking'
  media_health?: MediaHealth
  queue?: QueueHealth
  db: 'ok' | 'error'
  whisper_model: {
    /** 当前选中的模型 size，例如 'tiny' / 'base' / 'large-v3' */
    size: string | null
    /** 转写器类型 */
    type: string | null
    /** 是否已完整下载到本地（仅本地引擎有意义） */
    downloaded: boolean
    /** 是否实际检查过 —— 在线引擎跳过检查时为 false */
    checked: boolean
  }
}

export interface MediaHealth {
  status: 'unknown' | 'checking' | 'ok' | 'error'
  checking: boolean
  verified_at: string | null
  error: { kind: string; message: string; tool: string; returncode?: number | null } | null
  tools: Record<string, { path: string | null; status: string; verified_at: string | null }>
  refresh?: MediaRefresh | null
}
export interface MediaRefresh {
  status: 'applied' | 'busy' | 'checking' | 'read_failed' | 'validation_failed'
  applied: boolean
  message: string
  active?: Record<string, number>
  candidate_tools?: Record<string, { path: string | null; status: string }> | null
}
export interface QueueHealth {
  ready?: boolean
  paused: boolean
  reason?: { kind: string; message: string } | null
  counts?: Record<string, number>
  manual_paused?: boolean
  environment_paused?: boolean
  pause_reasons?: Array<{ kind?: string; message: string }>
  control_counts?: Record<string, number>
}
export const getQueueStatus = async (): Promise<QueueHealth> =>
  await request.get('/queue_status', { timeout: 10000, suppressToast: true })
export const setQueuePaused = async (paused: boolean): Promise<QueueHealth> => {
  if (!paused) {
    const { assertPersistenceWritable } = await import('@/store/persistenceStatus')
    assertPersistenceWritable()
  }
  const result: QueueHealth = await request.post('/queue_control', { paused }, { timeout: 15000, suppressToast: true })
  window.dispatchEvent(new Event('bilinote-task-control-changed'))
  return result
}
export const verifyMediaHealth = async (): Promise<{ media_health: MediaHealth; queue: QueueHealth; refresh: MediaRefresh }> =>
  await request.post('/media_health/verify', {}, { timeout: 15000, suppressToast: true })

/** 详细健康状态：用于设置页 / 启动诊断。后端始终返回 200，按字段判断各项。 */
export const getSysHealth = async (): Promise<SysHealth> => {
  return await request.get('/sys_health', { suppressToast: true })
}

/** 保留旧 systemCheck 函数名（App.tsx 启动时仍调用），返回值同 getSysHealth。 */
export const systemCheck = getSysHealth

export interface DeployStatus {
  backend: {
    status: string
    port: number
  }
  cuda: {
    available: boolean
    /** torch 是否安装（本工程通常不装，不代表 CUDA 不可用） */
    torch_installed?: boolean
    /** 检测引擎：ctranslate2 / none */
    engine?: string
    /** ctranslate2 检测到的 CUDA 设备数 */
    device_count?: number
    gpu_name: string | null
    driver_version?: string | null
  }
  whisper: {
    model_size: string
    transcriber_type: string
    /** 新增：模型是否已完整下载（fast-whisper 看 model.bin / mlx 看 config.json） */
    downloaded: boolean
  }
  ffmpeg: {
    available: boolean
  } & Partial<MediaHealth>
  queue?: QueueHealth
}

export const getDeployStatus = async (): Promise<DeployStatus> => {
  return await request.get('/deploy_status')
}

