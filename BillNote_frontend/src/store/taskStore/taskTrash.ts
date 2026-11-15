/** 回收协调不包含第二套存储：后端快照权威，前端只保存确认与恢复。 */
import { useTaskStore, UNGROUPED_ID } from './index'
import { useChatStore } from '../chatStore'
import { readingPositions, flushReadingPositions } from '../readingPosition'
import { flushTaskPersistence } from './persistence'
import { flushChatPersistence } from '../chatStore/persistence'
import { getPersistenceStatus } from '../persistenceStatus'
import { buildGroups } from '@/pages/HomePage/utils/taskGroups'
import { lockTaskActions } from '@/pages/HomePage/utils/taskControl'
import * as api from '@/services/taskTrash'
import type { TaskControlTarget, TaskControlItemResult } from '@/services/taskControlTypes'
import type { TrashItem, TrashSnapshot, TrashReferences } from '@/services/taskTrash'
import { isNoteRepository } from '../noteRepository'
import { recycleRepositoryNote, maintainRepositoryTrash, restoreRepositoryTrash,
  purgeRepositoryTrash, resolveRepositoryCapacity } from '../noteRepository/trash'

let work: Promise<unknown> = Promise.resolve()
let workError: unknown
let maintenanceError = false
let closing = false
const enqueue = <T,>(action: () => Promise<T>, maintenance = false): Promise<T> => {
  const next = work.then(action)
  work = next.then(() => { workError = undefined; maintenanceError = false }, error => { workError = error; maintenanceError = maintenance })
  return next
}
export const flushTaskTrash = async () => {
  await work
  if (isNoteRepository && closing && maintenanceError) {
    // 维护失败保留服务端记录；业务写入仍由其独立收据屏障核对，不重跑清理。
    workError = undefined
    maintenanceError = false
  }
  if (workError) {
    // 明确重试退出可重新确认持久化，不因一次旧读取失败永久卡住退出。
    // 未完成的操作仍保留在服务端账本，退出不冒充它们已经清理完成。
    await saveAll()
    await api.listTaskTrash()
    workError = undefined
  }
}
export const setTaskTrashClosing = (value: boolean) => { closing = value }
const changed = () => window.dispatchEvent(new Event('bilinote-trash-changed'))
const assertReady = (saving = false) => {
  const saved = getPersistenceStatus()
  if ((['history', 'chat', 'reading'] as const).some(name => saved[name].read !== 'ready' || saved[name].write === 'error') || (!saving && saved.closing))
    throw new Error('请先重试保存，再回收笔记。')
}
export function taskTrashReferences(): TrashReferences {
  const saved = getPersistenceStatus()
  const tasks = useTaskStore.getState().tasks
  return { complete: (['history', 'chat', 'reading'] as const).every(name => saved[name].read === 'ready' && saved[name].write !== 'error'), revision: String(Date.now()),
    tasks: tasks.map(task => {
      const images = new Set<string>()
      // 所有版本与聊天保留引用；这里只提交路径，不重复发送正文。
      const values = [task.markdown, task.completion, useChatStore.getState().chatHistory[task.id]]
      const visit = (value: unknown) => {
        if (typeof value === 'string') for (const match of value.matchAll(/(?<![\w:/])(?:https?:\/\/(?:localhost|127\.0\.0\.1)(?::\d+)?)?\/static\/screenshots\/[^\s<>"'()[\]]+/g)) images.add(match[0])
        else if (Array.isArray(value)) value.forEach(visit)
        else if (value && typeof value === 'object') Object.values(value).forEach(visit)
      }
      values.forEach(visit)
      return { id: task.id, images: [...images], video_ids: task.audioMeta?.video_id ? [task.audioMeta.video_id] : [] }
    }) }
}
async function saveAll(settling: readonly string[] = []) {
  await flushReadingPositions(settling)
  await Promise.resolve(flushChatPersistence())
  await flushTaskPersistence()
  assertReady(true)
}
async function finishRemoval(item: TrashItem) {
  let state = useTaskStore.getState()
  let current = state.tasks.find(task => task.id === item.task_id)
  if (current && (current.generation ?? 0) !== (item.generation ?? 0)) throw new Error('笔记已更新，请刷新后核对回收状态。')
  if (current) {
    await readingPositions.removeTask(item.task_id)
    useChatStore.getState().removeForTrash(item.task_id)
    // 附属保存期间其他篇可能编辑或重排，提交前重取，不能覆盖它们。
    state = useTaskStore.getState()
    current = state.tasks.find(task => task.id === item.task_id)
    if (current && (current.generation ?? 0) !== (item.generation ?? 0)) throw new Error('保存期间笔记已更新，请刷新历史。')
    const assignments = { ...state.assignments }
    delete assignments[item.task_id]
    const groupOrder = Object.fromEntries(Object.entries(state.groupOrder).map(([id, order]) => [id, order.filter(value => value !== item.task_id)]))
    useTaskStore.setState({ tasks: state.tasks.filter(task => task.id !== item.task_id), assignments, groupOrder,
      currentTaskId: state.currentTaskId === item.task_id ? null : state.currentTaskId })
  }
  await saveAll()
  return api.commitTaskRemoval(item.id, taskTrashReferences())
}
export function recycleTasks(targets: TaskControlTarget[], alreadyLocked = false, mode: 'trash' | 'permanent' = 'trash') {
  return enqueue(async () => {
    if (closing) throw new Error('正在保存退出，请稍后回收笔记。')
    assertReady()
    const release = alreadyLocked ? () => {} : lockTaskActions(targets.map(target => target.task_id))
    if (!release) throw new Error('任务正在编辑，请稍后重试')
    const rows: TaskControlItemResult[] = []
    try {
      await saveAll()
      if (isNoteRepository) {
        for (const target of targets) {
          try {
            const task = useTaskStore.getState().tasks.find(value => value.id === target.task_id)
            if (!task) throw new Error('笔记已变化，请刷新后核对')
            useChatStore.getState().blockForTrash(task.id, true)
            const item = await recycleRepositoryNote(task.id, target.generation ?? task.generation ?? 0)
            if (mode === 'permanent' && item.state === 'capacity') await resolveRepositoryCapacity(item, true)
            else if (mode === 'permanent' && item.state === 'archived') await purgeRepositoryTrash(item)
            if (item.state === 'archived') useChatStore.getState().removeForTrash(task.id)
            rows.push({ ...target, status: item.state === 'archived' || (mode === 'permanent' && item.state === 'capacity') ? 'success' : 'failed',
              message: item.state === 'capacity' ? '回收站已满，请选择清理旧项或永久删除。'
                : item.state === 'waiting' ? '已保存回收请求，等待活动安全收尾' : '已回收并保存' })
          } catch (error) { rows.push({ ...target, status: 'failed', message: error instanceof Error && error.message.startsWith('后台')
            ? error.message : '回收结果待确认，请到回收站查看。' }) }
        }
        changed()
        return rows
      }
      let existing = await api.listTaskTrash()
      for (const target of targets) {
        try {
          const state = useTaskStore.getState()
          const task = state.tasks.find(value => value.id === target.task_id)
          if (!task || (target.generation !== undefined && target.generation !== (task.generation ?? 0))) throw new Error('任务不存在或代次已变化')
          useChatStore.getState().blockForTrash(task.id, true)
          let item = existing.items.find(value => value.task_id === task.id && !['purged', 'restored'].includes(value.state))
          if (item?.state === 'capacity' && mode === 'permanent') {
            // 同一快照的模式需显式后端转换；不可用新操作覆盖旧账本。
            throw new Error('请在回收站中明确选择永久删除此超限项')
          }
          if (!item) {
            const group = buildGroups(state).find(value => value.members.some(member => member.task.id === task.id))
            const snapshot: TrashSnapshot = { operation_id: crypto.randomUUID(), task: structuredClone(task), mode,
              context: { group_id: group?.id || UNGROUPED_ID, assignment: state.assignments[task.id],
                group: state.groups.find(value => value.id === group?.id), order: group?.members.map(value => value.task.id) || [],
                was_current: state.currentTaskId === task.id }, reading: await readingPositions.snapshotTask(task.id),
              chat: { messages: structuredClone(useChatStore.getState().chatHistory[task.id] || []), draft: useChatStore.getState().drafts[task.id] || '' } }
            item = await api.archiveTask(snapshot, taskTrashReferences())
            existing = { ...existing, items: [...existing.items, item] }
          } else if (['waiting', 'preparing', 'capacity'].includes(item.state)) item = await api.settleTaskTrash(item.id, taskTrashReferences())
          if (item.state === 'archive_ready') item = await finishRemoval(item)
          if (item.state === 'capacity') useChatStore.getState().blockForTrash(task.id, false)
          rows.push({ ...target, status: item.state === 'archived' || item.state === 'purged' ? 'success' : 'failed',
            message: item.state === 'capacity' ? '回收站已满，请在回收站清理旧项或选择永久删除。'
              : item.state === 'waiting' ? `已登记等待安全收尾，历史暂保留（${item.error || '等待写入结束'}）` : '已回收并保存' })
        } catch (error) {
          rows.push({ ...target, status: 'failed', message: error instanceof Error ? error.message : '回收尚未确认' })
        }
      }
      changed()
      return rows
    } finally { release() }
  })
}

export function maintainTrash() {
  return enqueue(async () => {
    if (closing) return
    assertReady()
    if (isNoteRepository) {
      const listing = await maintainRepositoryTrash()
      for (const item of listing.items) if (item.state === 'archived')
        useChatStore.getState().removeForTrash(item.task_id)
      changed()
      return
    }
    const listing = await api.listTaskTrash()
    for (let item of listing.items) {
      if (!['preparing', 'waiting', 'archive_ready'].includes(item.state)) continue
      useChatStore.getState().blockForTrash(item.task_id, true)
      if (item.state !== 'archive_ready') item = await api.settleTaskTrash(item.id, taskTrashReferences())
      if (item.state === 'archive_ready') await finishRemoval(item)
    }
    await api.maintainTaskTrash(taskTrashReferences())
    changed()
  }, true)
}

export function restoreTrash(item: TrashItem, destination?: string) {
  return enqueue(async () => {
    if (closing) throw new Error('退出保存中')
    await saveAll(isNoteRepository ? [item.task_id] : [])
    if (isNoteRepository) {
      await restoreRepositoryTrash(item, destination)
      useChatStore.getState().blockForTrash(item.task_id, false)
      window.dispatchEvent(new Event('bilinote-task-control-changed'))
      changed()
      return
    }
    const response = await api.restoreTaskTrash(item.id)
    const snapshot = response.snapshot
    let state = useTaskStore.getState()
    const exists = state.tasks.find(task => task.id === item.task_id)
    // 重开时允许重试已恢复到相同身份的一项，不覆盖用户后来编辑的内容。
    if (exists && JSON.stringify(exists) !== JSON.stringify(restoredTask(snapshot))) throw new Error('目标笔记已存在，请核对恢复状态。')
    const groups = buildGroups(state)
    const original = snapshot.context.group_id
    const target = destination || (groups.some(group => group.id === original) || original === UNGROUPED_ID ? original : '')
    if (!target) throw new Error('原分组不存在，请选择恢复归属')
    if (target !== UNGROUPED_ID && !groups.some(group => group.id === target)) throw new Error('恢复分组不存在')
    await readingPositions.restoreTask(item.task_id, snapshot.reading)
    useChatStore.getState().restoreFromTrash(item.task_id, snapshot.chat)
    state = useTaskStore.getState()
    const late = state.tasks.find(task => task.id === item.task_id)
    if (late && JSON.stringify(late) !== JSON.stringify(restoredTask(snapshot))) throw new Error('恢复期间目标笔记已更新，请核对恢复状态。')
    if (target !== UNGROUPED_ID && !buildGroups(state).some(group => group.id === target)) throw new Error('恢复期间分组已变化，请重新选择')
    if (!exists) {
      const order = [...(state.groupOrder[target] || groups.find(group => group.id === target)?.members.map(member => member.task.id) || [])]
      const originalOrder = snapshot.context.order
      const after = originalOrder.slice(originalOrder.indexOf(item.task_id) + 1).find(id => order.includes(id))
      const before = originalOrder.slice(0, originalOrder.indexOf(item.task_id)).reverse().find(id => order.includes(id))
      order.splice(after ? order.indexOf(after) : before ? order.indexOf(before) + 1 : order.length, 0, item.task_id)
      useTaskStore.setState({ tasks: [...state.tasks, restoredTask(snapshot)], assignments: { ...state.assignments, [item.task_id]: target },
        groupOrder: { ...state.groupOrder, [target]: order } })
    }
    await saveAll()
    await api.commitTaskRestore(item.id)
    useChatStore.getState().blockForTrash(item.task_id, false)
    // 复用现有只读同步，接纳取消前恰好落盘的完整成果，不重新生成。
    window.dispatchEvent(new Event('bilinote-task-control-changed'))
    changed()
  })
}
function restoredTask(snapshot: TrashSnapshot) {
  const task = structuredClone(snapshot.task)
  if (task.status !== 'SUCCESS') { task.status = 'PAUSED'; task.message = '从回收站恢复，等待手动继续'; task.queue = undefined }
  return task
}
export function emptyTrashItem(item: TrashItem) {
  return enqueue(async () => {
    if (closing) throw new Error('退出保存中')
    await saveAll(isNoteRepository ? [item.task_id] : [])
    if (isNoteRepository) {
      const result = await purgeRepositoryTrash(item)
      changed()
      return result
    }
    const result = await api.purgeTaskTrash(item.id, taskTrashReferences())
    changed()
    return result
  })
}

export function resolveTrashCapacity(item: TrashItem, permanent: boolean) {
  return enqueue(async () => {
    if (closing) throw new Error('退出保存中')
    await saveAll(isNoteRepository ? [item.task_id] : [])
    if (isNoteRepository) {
      await resolveRepositoryCapacity(item, permanent)
      useChatStore.getState().blockForTrash(item.task_id, false)
      changed()
      return
    }
    if (!permanent) {
      await api.cancelCapacity(item.id)
      useChatStore.getState().blockForTrash(item.task_id, false)
      changed()
      return
    }
    const state = useTaskStore.getState()
    const task = state.tasks.find(value => value.id === item.task_id)
    if (!task) throw new Error('当前笔记记录缺失，请刷新后核对。')
    const group = buildGroups(state).find(value => value.members.some(member => member.task.id === task.id))
    const snapshot: TrashSnapshot = { operation_id: item.id, task: structuredClone(task), mode: 'trash',
      context: { group_id: group?.id || UNGROUPED_ID, assignment: state.assignments[task.id],
        group: state.groups.find(value => value.id === group?.id), order: group?.members.map(value => value.task.id) || [],
        was_current: state.currentTaskId === task.id }, reading: await readingPositions.snapshotTask(task.id),
      chat: { messages: structuredClone(useChatStore.getState().chatHistory[task.id] || []), draft: useChatStore.getState().drafts[task.id] || '' } }
    useChatStore.getState().blockForTrash(task.id, true)
    const response = await api.permanentCapacity(item.id, snapshot, taskTrashReferences())
    if (response.state === 'archive_ready') await finishRemoval(response)
    changed()
  })
}
