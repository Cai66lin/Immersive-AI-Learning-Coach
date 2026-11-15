import type { Task, GroupMeta } from '@/store/taskStore'
import { buildGroups } from '@/pages/HomePage/utils/taskGroups'
import type { GroupOrder } from '@/pages/HomePage/utils/taskOrder'

export interface HistorySourceRow {
  id: string
  title: string
  groupId: string
  groupName: string
  available: boolean
  reason: string
  notice?: string
}

/** 只整理历史元数据；选择、筛选和预选不冻结正文或调用模型。 */
export function historySourceRows(
  tasks: Task[],
  groups: GroupMeta[],
  assignments: Record<string, string>,
  groupOrder: GroupOrder = {}
): HistorySourceRow[] {
  return buildGroups({ tasks, groups, assignments, groupOrder }).flatMap(group =>
    group.members.map(({ task }) => {
      const versions = task.markdown
      const content = typeof versions === 'string' ? versions : versions?.at(-1)?.content
      const reason =
        task.repository?.headRevisionId
          ? ''
          : task.repository
            ? '暂无已保存的笔记版本'
            : task.status !== 'SUCCESS'
          ? `任务尚未完成（${task.status}）`
          : typeof content !== 'string' || !content.trim()
            ? '没有可用的已保存正文'
            : ''
      return {
        id: task.id,
        title: task.audioMeta?.title || task.formData?.video_url || '未命名笔记',
        groupId: group.id,
        groupName: group.name,
        available: !reason,
        reason,
      }
    })
  )
}

export function selectedHistorySources(rows: HistorySourceRow[], ids: string[]) {
  if (!ids.length || new Set(ids).size !== ids.length) throw new Error('请选择不重复的历史笔记')
  return ids.map(id => {
    const row = rows.find(row => row.id === id)
    if (!row || !row.available) throw new Error('所选笔记不可用或已变化，请核对选择')
    return { id: row.id, title: row.title }
  })
}
