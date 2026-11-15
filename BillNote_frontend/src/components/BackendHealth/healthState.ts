import type { MediaHealth, QueueHealth } from '@/services/system'

/** 用户暂停原因不能被当作媒体失败，合并门禁时也只显示环境原因。 */
export function mediaFailure(media?: Partial<MediaHealth>, queue?: QueueHealth) {
  const environmentReason = queue?.pause_reasons?.find(reason => !['global_manual', 'user_manual', 'task_manual'].includes(reason.kind || ''))
    || (!queue?.manual_paused ? queue?.reason : null)
  const failed = media?.status === 'error' || !!(queue?.environment_paused && environmentReason?.kind !== 'checking')
  return { failed, message: media?.error?.message || (failed ? environmentReason?.message || '媒体工具尚未就绪' : '') }
}
