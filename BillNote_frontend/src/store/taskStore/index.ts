import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import { delete_task, generateNote } from '@/services/note.ts'
import { v4 as uuidv4 } from 'uuid'
import toast from 'react-hot-toast'
import { buildGroups } from '@/pages/HomePage/utils/taskGroups'
import { moveTaskBlock, reconcileGroupOrder, type GroupOrder, type DropPosition } from '@/pages/HomePage/utils/taskOrder'
import { UNGROUPED_ID } from './groupConstants'
import { useChatStore } from '@/store/chatStore'
import { flushChatPersistence } from '@/store/chatStore/persistence'
import { flushReadingPositions, readingPositions } from '@/store/readingPosition'
import { taskStorage, flushTaskPersistence, retryTaskPersistence } from './persistence'
import { assertPersistenceWritable, getPersistenceStatus, registerPersistenceRetry } from '../persistenceStatus'
import { applyTaskContentPatch, applyTaskSyncPatches, type TaskSyncPatch } from './taskPatch'
import { canRestartUncertain, hasActiveGeneration, isTaskActionLocked, lockTaskActions, statusAfterControl } from '@/pages/HomePage/utils/taskControl'
import type { TaskQueueState, TaskControlTarget, TaskControlItemResult } from '@/services/taskControlTypes'
import { isProjectDesktop } from '@/utils/apiBase'
import { isNoteRepository } from '@/store/noteRepository'
import { serverGroups } from '@/store/noteRepository/groups'
import { noteEditing } from '@/store/noteRepository/editing'
export { UNGROUPED_ID } from './groupConstants'
let noteSelectionEpoch = 0


export type TaskStatus = 'PENDING' | 'RUNNING' | 'SUCCESS' | 'FAILD' | 'FAILED' | 'PARSING' | 'DOWNLOADING' | 'TRANSCRIBING' | 'SUMMARIZING' | 'SAVING' | 'PAUSING' | 'PAUSED' | 'INTERRUPTED' | 'CANCELLED'

export interface Completion {
  status: 'complete' | 'partial'
  total: number
  succeeded: number
  failed: number
  items: Array<{ timestamp: number; url: string | null; reason: string | null }>
}
export interface Repair {
  state: string
  automatic_attempts: number
  manual: boolean
  message: string
}

export interface AudioMeta {
  cover_url: string
  duration: number
  file_path: string
  platform: string
  raw_info: any
  title: string
  video_id: string
}

export interface Segment {
  start: number
  end: number
  text: string
}

export interface Transcript {
  full_text: string
  language: string
  raw: any
  segments: Segment[]
}
export interface Markdown {
  resourceMaps?: import('@/services/noteRepository').NoteResourceMap[]
  generation?: number
  resultRevision?: number
  completion?: Completion | null
  ver_id: string
  content: string
  style: string
  model_name: string
  created_at: string
}

export interface Task {
  repository?: { headRevisionId: string | null; runId: string | null; loaded: boolean; uncertain?: boolean;
    source?: { status: string; resumeReason: string; attribution: 'unknown' | 'recorded' } }
  historyTransfer?: {
    packageId: string
    sourceStatus: TaskStatus
    resumeReason: string
    imageGaps?: { path: string; reason: 'source_not_found' }[]
  }
  projectImported?: boolean
  resultToken?: string | null
  generation?: number
  resultRevision?: number
  completion?: Completion | null
  repair?: Repair | null
  queue?: TaskQueueState
  message?: string
  id: string
  markdown: string|Markdown [] //为了兼容之前的笔记
  transcript: Transcript
  status: TaskStatus
  audioMeta: AudioMeta
  createdAt: string
  formData: {
    video_url: string
    link?: boolean
    screenshot?: boolean
    platform: string
    quality: string
    model_name: string
    provider_id: string
    style?: string
    format?: string[]
    extras?: string
    video_understanding?: boolean
    archive_media?: boolean
    video_interval?: number
    grid_size?: number[]
  }
}

export type GroupKind = 'auto' | 'manual'
/** 手动组/自动组的持久化元数据 */
export interface GroupMeta {
  id: string // manual: uuid；auto: 'auto:' + BV
  kind: GroupKind
  name?: string // 显示名（手动组或自动组用户改名）；未设置时自动组用公共前缀默认名
  bv?: string // auto 组依据：同一 BV 的多P
  fallbackName?: string // 原合集任务删光后，保留显式归组时的组名
}
/** “未分组”的特殊归属标记 */

interface TaskStore {
  tasks: Task[]
  currentTaskId: string | null
  /** 手动组 + 用户改过名的自动组；自动聚合组由 tasks 即时派生 */
  groups: GroupMeta[]
  /** taskId -> groupId（__ungrouped__ 表示显式移出到未分组）；缺省=默认（自动匹配或未分组） */
  assignments: Record<string, string>
  groupOrder: GroupOrder
  moveTasks: (taskIds: string[], target: DropPosition) => boolean
  resetGroupOrder: (groupId: string) => void
  createGroup: (name: string) => string
  renameGroup: (id: string, name: string) => void
  deleteGroup: (id: string) => void
  assignTask: (taskId: string, groupId: string) => void
  assignTasks: (taskIds: string[], groupId: string | null, autoGroupName?: string) => void
  removeAssignment: (taskId: string) => void
  addPendingTask: (taskId: string, platform: string, formData: Task['formData'], generation?: number) => void
  updateTaskContent: (id: string, data: Partial<Omit<Task, 'id' | 'createdAt'>>) => void
  updateTaskContents: (patches: readonly TaskSyncPatch[]) => void
  removeTask: (id: string, silent?: boolean) => Promise<void>
  removeTasksLocal: (targets: TaskControlTarget[]) => Promise<TaskControlItemResult[]>
  applyControlResults: (results: TaskControlItemResult[]) => void
  clearTasks: () => void
  setCurrentTask: (taskId: string | null) => void
  getCurrentTask: () => Task | null
  retryTask: (id: string, payload?: Task['formData']) => Promise<void>
}

export const useTaskStore = create<TaskStore>()(
  persist(
    (setState, get) => {
      // 所有成员变化入口统一补齐顺序；只更新当前预览时不做分组计算。
      const set = (update: Partial<TaskStore> | ((state: TaskStore) => Partial<TaskStore>)) =>
        setState(state => {
          const patch = typeof update === 'function' ? update(state) : update
          if (!('tasks' in patch || 'groups' in patch || 'assignments' in patch || 'groupOrder' in patch)) return patch
          const next = { ...state, ...patch }
          const result = { ...patch, groupOrder: reconcileGroupOrder(buildGroups(next), next.groupOrder) }
          if (isNoteRepository && ('groups' in patch || 'assignments' in patch || 'groupOrder' in patch))
            serverGroups.enqueue({ ...next, groupOrder: result.groupOrder })
          return result
        })
      return {
      tasks: [],
      currentTaskId: null,
      groups: [],
      assignments: {},
      groupOrder: {},

      resetGroupOrder: groupId => { assertPersistenceWritable(); set(state => {
        const order = { ...state.groupOrder }
        delete order[groupId]
        return { groupOrder: order }
      }) },

      moveTasks: (taskIds, target) => {
        assertPersistenceWritable()
        // 同步计算后一次提交，失效或无变化放置不触发持久化写入。
        const state = get()
        const view = buildGroups(state)
        const destination = view.find(group => group.id === target.groupId)
        if (!destination && target.groupId !== UNGROUPED_ID) return false
        const result = moveTaskBlock(view, state.groupOrder, taskIds, target)
        if (!result) return false
        const source = new Map(view.flatMap(group => group.members.map(member => [member.task.id, group.id] as const)))
        const assignments = { ...state.assignments }
        for (const id of result.ids) {
          if (source.get(id) !== target.groupId) assignments[id] = target.groupId
        }
        let groups = state.groups
        if (destination?.kind === 'auto') {
          const index = groups.findIndex(group => group.id === target.groupId)
          if (index < 0) {
            groups = [...groups, { id: destination.id, kind: 'auto', bv: destination.bv, fallbackName: destination.name }]
          } else if (!groups[index].fallbackName) {
            groups = [...groups]
            groups[index] = { ...groups[index], fallbackName: destination.name }
          }
        }
        set({ assignments, groups, groupOrder: result.order })
        return true
      },

      createGroup: name => {
        assertPersistenceWritable()
        const id = uuidv4()
        set(state => ({ groups: [...state.groups, { id, kind: 'manual', name }] }))
        return id
      },

      renameGroup: (id, name) => {
        assertPersistenceWritable()
        set(state => {
          const idx = state.groups.findIndex(g => g.id === id)
          if (idx >= 0) {
            const next = [...state.groups]
            next[idx] = { ...next[idx], name }
            return { groups: next }
          }
          // 自动组改名：之前没有元数据则创建（id=auto:<bv>）
          const bv = id.startsWith('auto:') ? id.slice(5) : undefined
          return { groups: [...state.groups, { id, kind: 'auto', name, bv }] }
        })
      },

      deleteGroup: id => {
        assertPersistenceWritable()
        set(state => {
          // 删除手动组：清掉指向它的 assignment（成员按规则回落）
          const nextAssign = { ...state.assignments }
          for (const t of Object.keys(nextAssign)) {
            if (nextAssign[t] === id) delete nextAssign[t]
          }
          return { groups: state.groups.filter(g => g.id !== id), assignments: nextAssign }
        })
      },

      assignTask: (taskId, groupId) => { assertPersistenceWritable()
        set(state => ({ assignments: { ...state.assignments, [taskId]: groupId } })) },

      assignTasks: (taskIds, groupId, autoGroupName) => {
        assertPersistenceWritable()
        set(state => {
          const validIds = new Set(state.tasks.map(task => task.id))
          const nextAssign = { ...state.assignments }
          for (const id of taskIds) {
            if (!validIds.has(id)) continue
            if (groupId === null) delete nextAssign[id]
            else nextAssign[id] = groupId
          }

          let nextGroups = state.groups
          if (groupId?.startsWith('auto:') && autoGroupName) {
            const index = state.groups.findIndex(group => group.id === groupId)
            if (index < 0) {
              nextGroups = [
                ...state.groups,
                {
                  id: groupId,
                  kind: 'auto' as const,
                  bv: groupId.slice(5),
                  fallbackName: autoGroupName,
                },
              ]
            } else if (!state.groups[index].fallbackName) {
              nextGroups = [...state.groups]
              nextGroups[index] = { ...nextGroups[index], fallbackName: autoGroupName }
            }
          }
          return { assignments: nextAssign, groups: nextGroups }
        })
      },

      removeAssignment: taskId => {
        assertPersistenceWritable()
        set(state => {
          const next = { ...state.assignments }
          delete next[taskId]
          return { assignments: next }
        })
      },

      addPendingTask: (taskId: string, platform: string, formData: Task['formData'], generation?: number) =>

        set(state => ({
          tasks: [
            {
              formData: formData,
              generation,
              id: taskId,
              status: 'PENDING',
              markdown: '',
              platform: platform,
              transcript: {
                full_text: '',
                language: '',
                raw: null,
                segments: [],
              },
              createdAt: new Date().toISOString(),
              audioMeta: {
                cover_url: '',
                duration: 0,
                file_path: '',
                platform: '',
                raw_info: null,
                title: '',
                video_id: '',
              },
            },
            ...state.tasks,
          ],
          currentTaskId: taskId, // 默认设置为当前任务
        })),

      updateTaskContent: (id, data) => {
          if ((isProjectDesktop || isNoteRepository) && useChatStore.getState().trashBlocked[id]) return
          const current = get().tasks.find(task => task.id === id)
          if (!current) return
          const updated = applyTaskContentPatch(current, data)
          if (updated === current) return
          set(state => ({ tasks: state.tasks.map(task => task === current ? updated : task) }))
      },
      updateTaskContents: patches => {
        const current = get().tasks
        const updated = applyTaskSyncPatches(current, patches, id => isTaskActionLocked(id) || !!((isProjectDesktop || isNoteRepository) && useChatStore.getState().trashBlocked[id]))
        if (updated !== current) set({ tasks: updated })
      },

      getCurrentTask: () => {
        const currentTaskId = get().currentTaskId
        return get().tasks.find(task => task.id === currentTaskId) || null
      },
      retryTask: async (id: string, payload?: any) => {

        if (isTaskActionLocked(id)) {
          toast.error('此任务正在执行编辑操作，请稍后重试')
          if (payload?.restart_confirmation) throw new Error('当前笔记操作尚未结束')
          return
        }

        if (!id){
          toast.error('任务不存在')
          return
        }
        const task = get().tasks.find(task => task.id === id)
        if (!isNoteRepository) console.log('retry',task)
        if (!task) return
        const restart = payload?.restart_confirmation
        const confirmedRestart = restart?.confirmed === true && typeof restart.operation_id === 'string' &&
          restart.run_id === task.repository?.runId && canRestartUncertain(task)
        if (isNoteRepository && (restart && !confirmedRestart || hasActiveGeneration(task) && !confirmedRestart)) {
          toast.error('当前笔记仍有生成活动或待确认的调用结果，请先核对状态')
          if (restart) throw new Error('重新生成确认已失效')
          return
        }
        const release = isNoteRepository ? lockTaskActions([id]) : null
        if (isNoteRepository && !release) {
          if (restart) throw new Error('当前笔记操作尚未结束')
          return
        }

        const { restart_confirmation: confirmation, ...newFormData } = payload || task.formData
        let submittedGeneration: number | undefined
        let submittedQueue: TaskQueueState | undefined
        try {
          const submitted = await generateNote({
            ...newFormData,
            task_id: id,
            ...(confirmation ? { restart_confirmation: confirmation } : {}),
          })
          if (isNoteRepository && (!Number.isSafeInteger(submitted.generation) || submitted.generation < 1 || !submitted.queue)) {
            throw Object.assign(new Error('生成受理结果尚未确认'), { code: -1 })
          }
          if (confirmation && (!submitted.run_id || submitted.queue?.generation !== submitted.generation)) {
            throw Object.assign(new Error('重新生成受理身份尚未确认'), { code: -1 })
          }
          submittedGeneration = submitted.generation
          submittedQueue = submitted.queue
          set(state => ({
            tasks: state.tasks.map(t => {
              if (t.id !== id) return t
              // 已读回的同代或更新权威运行，不被较早的受理响应降级。
              if (isNoteRepository && submittedGeneration !== undefined &&
                ((t.generation ?? 0) > submittedGeneration ||
                  (t.generation === submittedGeneration && !!t.repository?.runId))) return t
              return { ...t, formData: newFormData, status: 'PENDING', generation: submittedGeneration,
                ...(submitted.run_id && t.repository ? { repository: { ...t.repository, runId: submitted.run_id, uncertain: false } } : {}),
                queue: submittedQueue, completion: null, repair: null }
            }),
          }))
        } catch (e: any) {
          if (isNoteRepository && e?.code === -1) {
            // 网络失败不能证明未受理；等待原权威读取核对，不允许直接重复提交。
            set(state => ({ tasks: state.tasks.map(t => t.id === id && t.repository &&
              t.generation === task.generation && t.repository.runId === task.repository?.runId
              ? { ...t, repository: { ...t.repository, uncertain: true }, message: '生成提交结果尚未确认，请等待服务端状态核对' } : t) }))
          }
          // 就绪门禁：转写模型未下载好。不要把任务标成 PENDING（会一直转），
          // 给提示让用户先去下载。
          if (e?.data?.reason === 'transcriber_model_not_ready') {
            toast.error(
              e?.data?.downloading
                ? '转写模型正在下载中，请稍候再重试'
                : '转写模型尚未下载，请先去「设置 → 音频转写配置」页下载',
            )
            return
          }
          console.error('重试任务失败：', e)
          if (confirmation) throw e
          return
        } finally {
          release?.()
        }
      },


      removeTask: async (id, silent = false) => {
        assertPersistenceWritable()
        if (isProjectDesktop || isNoteRepository) {
          const task = get().tasks.find(value => value.id === id)
          if (!task) return
          if (!window.confirm('移入回收站并保留30天？可恢复笔记版本、阅读位置和问答记录。')) return
          await noteEditing.saveDraft(id)
          const { recycleTasks } = await import('./taskTrash')
          const [result] = await recycleTasks([{ task_id: id, generation: task.generation }])
          if (result.status !== 'success') throw new Error(result.message)
          if (!silent) toast.success('已移入回收站')
          return
        }
        const task = get().tasks.find(t => t.id === id)
        if (!task) return
        const release = lockTaskActions([id])
        if (!release) throw new Error('此任务已有正在执行的编辑操作')
        try {
          await delete_task({ task_id: id, video_id: task.audioMeta?.video_id,
            platform: task.formData?.platform, generation: task.generation }, true)
          const [result] = await get().removeTasksLocal([{ task_id: id, generation: task.generation }])
          if (result.status === 'failed') throw new Error(result.message)
          if (!silent) toast.success('任务已删除并保存')
        } finally { release() }
      },

      /** 仅接收后端已确认取消的目标；一次状态提交，避免逐篇重写整个历史。 */
      removeTasksLocal: async targets => {
        if (isNoteRepository) return targets.map(target => ({ ...target, status: 'failed' as const,
          message: '回收状态待确认，请刷新历史。' }))
        const results: TaskControlItemResult[] = []
        for (const target of targets) {
          const task = get().tasks.find(item => item.id === target.task_id)
          if (task?.generation && target.generation !== undefined && task.generation !== target.generation) {
            results.push({ ...target, status: 'failed', message: '笔记已生成新版本，请刷新后核对回收状态。' })
            continue
          }
          try {
            await readingPositions.removeTask(target.task_id)
            useChatStore.getState().removeDraft(target.task_id)
            results.push({ ...target, status: 'success', message: '已取消并清理本地记录' })
          } catch (error) {
            results.push({ ...target, status: 'failed', message: `后台已取消，本地附属清理失败，历史暂保留：${error instanceof Error ? error.message : String(error)}` })
          }
        }
        try { await flushChatPersistence() }
        catch (error) {
          return results.map(row => row.status === 'success' ? { ...row, status: 'failed', message: `后台已取消，聊天草稿保存失败，历史暂保留：${String(error)}` } : row)
        }
        const removals = new Set<string>()
        for (const row of results) {
          if (row.status !== 'success') continue
          const current = get().tasks.find(item => item.id === row.task_id)
          if (current?.generation && row.generation !== undefined && current.generation !== row.generation) {
            row.status = 'failed'
            row.message = '清理期间笔记已更新，请刷新历史。'
          } else removals.add(row.task_id)
        }
        set(state => {
          const assignments = { ...state.assignments }
          for (const id of removals) delete assignments[id]
          return { tasks: state.tasks.filter(task => !removals.has(task.id)), assignments,
            currentTaskId: state.currentTaskId && removals.has(state.currentTaskId) ? null : state.currentTaskId }
        })
        try { await flushTaskPersistence() }
        catch (error) {
          return results.map(row => row.status === 'success' ? { ...row, status: 'failed', message: `后台已取消，但历史保存失败；请勿关闭应用，重试失败项：${String(error)}` } : row)
        }
        return results
      },

      applyControlResults: results => set(state => ({
        tasks: state.tasks.map(task => {
          const row = results.find(item => item.task_id === task.id && item.queue && item.status !== 'failed')
          if (!row?.queue || (task.generation && row.generation !== undefined && row.generation !== task.generation)) return task
          return { ...task, generation: row.generation ?? task.generation, queue: row.queue,
            repair: row.queue.repair ?? task.repair, status: statusAfterControl(task, row.queue), message: row.message }
        }),
      })),

      clearTasks: async () => {
        for (const task of [...get().tasks]) await get().removeTask(task.id, true)
        set({ currentTaskId: null, assignments: {}, groupOrder: {} })
      },

      setCurrentTask: taskId => {
        if (get().currentTaskId === taskId) return
        const epoch = ++noteSelectionEpoch
        const draft = get().currentTaskId ? noteEditing.snapshot(get().currentTaskId!) : undefined
        if (isNoteRepository && (draft?.dirty || draft?.saving)) {
          void noteEditing.settle().then(() => {
            if (epoch !== noteSelectionEpoch) return
            void flushReadingPositions().catch(() => {})
            set({ currentTaskId: taskId })
          }).catch(() => toast.error('正文草稿尚未保存，请重试后切换笔记'))
          return
        }
        void Promise.resolve(flushReadingPositions()).catch(error => console.error('切换笔记时位置尚未保存：', error))
        void Promise.resolve().then(flushChatPersistence).catch(() => { /* 浏览切换不撤销，保存错误由全局提示呈现。 */ })
        set({ currentTaskId: taskId })
      },
      }
    },
    {
      name: 'task-storage',
      storage: taskStorage,
      partialize: state => ({ tasks: state.tasks, currentTaskId: state.currentTaskId,
        groups: state.groups, assignments: state.assignments, groupOrder: state.groupOrder }),
    }
  )
)

registerPersistenceRetry('history', async () => {
  if (getPersistenceStatus().history.read === 'error') await useTaskStore.persist.rehydrate()
  if (getPersistenceStatus().history.read !== 'ready') throw new Error('历史读取失败，请重试。')
  await retryTaskPersistence()
})
