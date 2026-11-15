import type { Task } from '@/store/taskStore'

/** 只固定用户已选笔记；不猜生产模型映射，不把运行任务当作可用课程。 */
export function learningNotes(tasks: Task[], selected: { id: string; title: string }[]) {
  return selected.map(item => {
    const task = tasks.find(task => task.id === item.id)
    if (!task || (!task.repository?.headRevisionId && task.status !== 'SUCCESS')) throw new Error('所选笔记已变化，请返回分组重新选择')
    const versions = task.markdown
    const last = Array.isArray(versions) ? (task.repository?.headRevisionId ? versions.find(row => row.ver_id === task.repository?.headRevisionId) : versions[versions.length - 1]) : null
    const content = typeof versions === 'string' ? versions : last?.content
    if (typeof content !== 'string' && !task.repository?.headRevisionId) throw new Error('所选笔记尚无可用正文')
    return { task_id: task.id, title: item.title, content: task.repository ? '' : content ?? '',
      version: task.repository?.headRevisionId || last?.ver_id || `${task.generation ?? 0}:${task.resultRevision ?? 1}` }
  })
}
