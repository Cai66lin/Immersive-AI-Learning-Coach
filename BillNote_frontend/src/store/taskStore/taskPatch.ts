import { v4 as uuidv4 } from 'uuid'
import type { Task, Markdown } from './index'
import { sameTaskPatch } from './equality'

export type TaskContentPatch = Partial<Omit<Task, 'id' | 'createdAt'>>
export type TaskSyncPatch = { id: string; expected: Task; data: TaskContentPatch }

/** 单篇与批量共用归并，保留旧格式、版本身份及同代次修订规则。 */
export function applyTaskContentPatch(task: Task, data: TaskContentPatch): Task {
  if (data.generation !== undefined && data.generation === task.generation &&
      data.resultRevision !== undefined && task.resultRevision !== undefined &&
      data.resultRevision < task.resultRevision) return task
  if ((task.generation && data.generation && data.generation < task.generation) || sameTaskPatch(task, data)) return task
  if (typeof data.markdown !== 'string') return { ...task, ...data }
  const prev = task.markdown
  if (data.generation && Array.isArray(prev)) {
    const index = prev.findIndex(version => version.generation === data.generation)
    if (index >= 0) {
      const version = prev[index]
      // 严格旧修订不能通过元数据合并推进结果标记。
      if ((version.resultRevision || 1) > (data.resultRevision || 1)) return task
      if ((version.resultRevision || 1) === (data.resultRevision || 1)) {
        // 同修订却正文不同属于不一致结果，不能保留旧正文却签收新标记。
        if (version.content !== data.markdown) return task
        const merged = { ...task, ...data, markdown: prev, status: data.status ?? task.status,
          resultToken: data.resultToken ?? task.resultToken }
        return sameTaskPatch(task, merged) ? task : merged
      }
      const revised = [...prev]
      revised[index] = { ...version, content: data.markdown,
        completion: data.completion, resultRevision: data.resultRevision }
      return { ...task, ...data, markdown: revised }
    }
  }
  if (task.status === 'SUCCESS' && Array.isArray(prev) && prev[0] &&
      !prev[0].generation && prev[0].content === data.markdown) {
    const matched = [...prev]
    matched[0] = { ...prev[0], generation: data.generation,
      resultRevision: data.resultRevision, completion: data.completion }
    return { ...task, ...data, markdown: matched }
  }
  const newVersion: Markdown = {
    generation: data.generation, resultRevision: data.resultRevision, completion: data.completion,
    ver_id: `${task.id}-${uuidv4()}`, content: data.markdown, style: task.formData.style || '',
    model_name: task.formData.model_name || '', created_at: new Date().toISOString(),
  }
  const versions = Array.isArray(prev) ? prev : typeof prev === 'string' && prev ? [{
    ver_id: `${task.id}-${uuidv4()}`, content: prev, style: task.formData.style || '',
    model_name: task.formData.model_name || '', created_at: new Date().toISOString(),
  }] : []
  return { ...task, ...data, markdown: [newVersion, ...versions] }
}

/** 请求前引用作为冲突依据；任务数组只变换一次，其他状态由store保留最新值。 */
export function applyTaskSyncPatches(tasks: Task[], patches: readonly TaskSyncPatch[],
  locked: (id: string) => boolean = () => false): Task[] {
  if (!patches.length) return tasks
  const byId = new Map<string, TaskSyncPatch[]>()
  for (const patch of patches) {
    const items = byId.get(patch.id) ?? []
    items.push(patch)
    byId.set(patch.id, items)
  }
  let changed = false
  const next = tasks.map(task => {
    if (locked(task.id)) return task
    let updated = task
    for (const patch of byId.get(task.id) ?? []) {
      if (patch.expected !== task) continue
      updated = applyTaskContentPatch(updated, patch.data)
    }
    changed ||= updated !== task
    return updated
  })
  return changed ? next : tasks
}
