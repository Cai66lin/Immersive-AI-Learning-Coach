import type { TransferOperation } from '@/services/noteTransfer'

export type TransferTab = 'import' | 'export' | 'history'

export const familyText: Record<string, string> = {
  reading: '阅读位置',
  drafts: '草稿',
  groups: '分组信息',
  memberships: '分组归属与排序',
  notes: '笔记当前版本',
  runs: '生成任务',
  calls: '模型调用记录',
  revisions: '笔记版本',
  messages: '问答消息',
  provenance: '来源记录',
  source_details: '来源详情',
  resource_maps: '版本资源映射',
  source_deletions: '防重导标记',
}

export function isRunning(item: TransferOperation) {
  return ['queued', 'working', 'uploading', 'publishing', 'cancelling'].includes(item.state)
}

export function canCancel(item: TransferOperation) {
  return !['completed', 'cancelled', 'publishing', 'cancelling'].includes(item.state)
}

export function formatBytes(value?: number) {
  if (value == null || !Number.isFinite(value)) return '大小待核对'
  if (value < 1024) return `${value} B`
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KB`
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MB`
  return `${(value / 1024 ** 3).toFixed(2)} GB`
}

export function importStep(item: TransferOperation | null) {
  if (!item) return 0
  if (item.state === 'completed' || item.state === 'publishing' || (item.state === 'working' && item.phase === 'preparing_publication')) return 2
  if (
    item.progress.archive_sha256 ||
    ['uploaded', 'validating', 'awaiting_confirmation'].includes(item.phase)
  )
    return 1
  return 0
}

export function operationPresentation(item: TransferOperation) {
  const label = item.kind === 'import' ? '导入' : '导出'
  switch (item.state) {
    case 'queued':
      return {
        title: `等待${label}`,
        description: '已加入队列，可在操作记录查看进度。',
        tone: 'blue',
      }
    case 'working':
      return {
        title: item.phase === 'preparing_publication' ? '正在准备保存导入资料' : item.kind === 'import' ? '正在检查资料包' : '正在准备导出文件',
        description: '正在处理，可在操作记录查看进度。',
        tone: 'blue',
      }
    case 'uploading':
      return {
        title: '正在接收资料包',
        description: '接收完成后将检查资料包。',
        tone: 'blue',
      }
    case 'publishing':
      return {
        title: '正在保存导入资料',
        description: '正在保存这批笔记，请稍候。',
        tone: 'blue',
      }
    case 'completed':
      return {
        title: `${label}完成`,
        description:
          item.kind === 'import'
            ? '笔记已保存到生成历史。'
            : '导出文件已准备好，可以下载到本机。',
        tone: 'green',
      }
    case 'cancelling':
      return {
        title: `正在取消${label}`,
        description: '正在结束操作，已保存的资料可在生成历史查看。',
        tone: 'amber',
      }
    case 'cancelled':
      return {
        title: `${label}已取消`,
        description: '操作已取消，已保存的资料可在生成历史查看。',
        tone: 'muted',
      }
    case 'failed':
      return {
        title: `${label}未完成`,
        description:
          '请查看问题详情，重新检查或选择其他文件。',
        tone: 'red',
      }
    case 'interrupted':
      return {
        title: `${label}已中断`,
        description: '请刷新状态，查看当前进度和可用操作。',
        tone: 'amber',
      }
    case 'ready':
      if (item.kind === 'import' && item.phase === 'awaiting_confirmation')
        return {
          title: '资料检查完成，等待确认',
          description: '核对内容与差异后，点击“确认导入”。',
          tone: 'blue',
        }
      if (item.kind === 'import' && item.phase === 'uploaded')
        return {
          title: '文件已接收，等待检查',
          description: '点击下方按钮检查资料包。',
          tone: 'blue',
        }
      return {
        title: '等待下一步操作',
        description: '请核对当前状态，选择下一步操作。',
        tone: 'amber',
      }
    default:
      return {
        title: '状态待核对',
        description: '结果待确认，请刷新状态。',
        tone: 'amber',
      }
  }
}

export const toneClasses: Record<string, string> = {
  blue: 'border-blue-200 bg-blue-50 text-blue-950',
  green: 'border-emerald-200 bg-emerald-50 text-emerald-950',
  amber: 'border-amber-200 bg-amber-50 text-amber-950',
  red: 'border-red-200 bg-red-50 text-red-950',
  muted: 'border-neutral-200 bg-neutral-50 text-neutral-800',
}
