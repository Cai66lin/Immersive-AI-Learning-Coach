import { FC, useMemo, useState, useLayoutEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { useTaskStore } from '@/store/taskStore'
import { flushTaskPersistence } from '@/store/taskStore/persistence'
import { assertPersistenceWritable, persistenceBlocked } from '@/store/persistenceStatus'
import { usePersistenceStatus } from '@/hooks/usePersistenceStatus'
import { UNGROUPED_ID } from '@/store/taskStore'
import { Button } from '@/components/ui/button.tsx'
import { Checkbox } from '@/components/ui/checkbox.tsx'
import { toast } from 'react-hot-toast'
import {
  Modal,
  Select,
  Dropdown,
  Input,
  Tooltip,
  Checkbox as AntCheckbox,
  type MenuProps,
} from 'antd'
import {
  MoreVertical,
  FolderPlus,
  GripVertical,
  Pencil,
  ChevronRight,
  ChevronDown,
  Trash2,
  FileText,
} from 'lucide-react'
import { buildGroups, TaskGroup } from '@/pages/HomePage/utils/taskGroups'
import LazyImage from '@/components/LazyImage.tsx'
import type { Task } from '@/store/taskStore'
import type { TaskControlAction } from '@/services/taskControlTypes'
import { canControlTask, isSourceOnlyTask } from '../utils/taskControl'
import { useHistoryGestures } from '../hooks/useHistoryGestures'
import type { LearningCandidate } from '@/store/learningAgentStore/types'
import { isDesktopWorkspace } from '@/utils/apiBase'
import NoteCover from './NoteCover'

interface NoteGroupsProps {
  onOpenTrash?: () => void
  onStartLearning?: (candidate: LearningCandidate) => void
  onNavigationContextChange?: (context: { search: string; blocked: boolean }) => void
  onSelect: (taskId: string) => void
  selectedId: string | null
  selectedIds: Set<string>
  onToggleTask: (id: string) => void
  onToggleTasks: (ids: string[]) => void
  onClearSelection: () => void
  onReplaceSelection: (ids: string[]) => void
  /** 父级导出或删除弹窗打开时取消手势。 */
  interactionBlocked?: boolean
  onExportSelected: () => void
  selectedCount: number
  exportableCount: number
  failedTotal: number
  onDeleteFailed?: () => void
  onTaskAction?: (action: TaskControlAction, ids: string[], visibleIds: string[]) => void
  /** 导出进行中（用于禁用按钮 + 显示文案，避免重复点击） */
  exporting?: boolean
}

/** 超长名称只显示前 10 个字 + 省略号；完整名由调用方 Tooltip 提供（悬停查看） */
function truncate10(name: string): string {
  const chars = Array.from(name)
  return chars.length > 10 ? `${chars.slice(0, 10).join('')}…` : name
}

/** 封面图（本地/网络） */
function Cover({ task, baseURL }: { task: Task; baseURL: string }) {
  if (task.repository) return <NoteCover noteId={task.id} />
  const cover = task.audioMeta.cover_url
  const platform = String((task as unknown as { platform?: string }).platform || '')
  if (platform === 'local') {
    return (
      <img
        src={cover || '/placeholder.png'}
        alt="封面"
        className="h-10 w-12 rounded-md object-cover"
      />
    )
  }
  return (
    <LazyImage
      src={cover ? `${baseURL}/image_proxy?url=${encodeURIComponent(cover)}` : '/placeholder.png'}
      alt="封面"
    />
  )
}

const NoteGroups: FC<NoteGroupsProps> = ({
  onOpenTrash,
  onStartLearning,
  onNavigationContextChange,
  onSelect,
  selectedId,
  selectedIds,
  onToggleTask,
  onToggleTasks,
  onClearSelection,
  onReplaceSelection,
  interactionBlocked: parentInteractionBlocked = false,
  onExportSelected,
  selectedCount,
  exportableCount,
  failedTotal,
  onDeleteFailed,
  onTaskAction,
  exporting = false,
}) => {
  usePersistenceStatus()
  const saveBlocked = persistenceBlocked()
  const [savingEdit, setSavingEdit] = useState(false)
  const interactionBlocked = parentInteractionBlocked || savingEdit
  const saveEdit = async (action: () => void | boolean, message: string) => {
    if (savingEdit) return
    setSavingEdit(true)
    try {
      assertPersistenceWritable()
      if (action() === false) {
        toast('位置未变化或目标已失效，未移动记录')
        return
      }
      await flushTaskPersistence()
      toast.success(message)
    } catch (error) {
      toast.error(
        `改动尚未确认保存：${error instanceof Error ? error.message : String(error)}；请勿直接关闭应用`
      )
    } finally {
      setSavingEdit(false)
    }
  }
  const tasks = useTaskStore(state => state.tasks)
  const groupsMeta = useTaskStore(state => state.groups)
  const assignments = useTaskStore(state => state.assignments)
  const groupOrder = useTaskStore(state => state.groupOrder)
  const moveTasks = useTaskStore(state => state.moveTasks)
  const resetGroupOrder = useTaskStore(state => state.resetGroupOrder)
  const removeTask = useTaskStore(state => state.removeTask)
  const createGroup = useTaskStore(state => state.createGroup)
  const renameGroup = useTaskStore(state => state.renameGroup)
  const deleteGroup = useTaskStore(state => state.deleteGroup)
  const assignTasks = useTaskStore(state => state.assignTasks)

  const baseURL = String(import.meta.env.VITE_API_BASE_URL || 'api').replace(/\/$/, '')

  const [search, setSearch] = useState('')
  const [editing, setEditing] = useState(false)
  const [confirmation, setConfirmation] = useState<{
    kind: 'task' | 'group' | 'dissolve'
    id: string
    name: string
  } | null>(null)
  const [deleting, setDeleting] = useState(false)
  // 收起的分组（默认全展开）
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set())
  // 新建/重命名弹窗
  const [creating, setCreating] = useState(false)
  const [newGroupName, setNewGroupName] = useState('')
  const [renameTarget, setRenameTarget] = useState<TaskGroup | null>(null)
  const [renameValue, setRenameValue] = useState('')
  // 移动任务弹窗
  const [moveSelection, setMoveSelection] = useState<{ ids: string[]; bulk: boolean } | null>(null)
  const [moveTarget, setMoveTarget] = useState<string | undefined>()

  const manualGroups = groupsMeta.filter(g => g.kind === 'manual')
  const allGroups = useMemo(
    () => buildGroups({ tasks, groups: groupsMeta, assignments, groupOrder }),
    [tasks, groupsMeta, assignments, groupOrder]
  )
  const autoGroups = allGroups.filter(group => group.kind === 'auto')

  // 分组视图
  const view = useMemo(() => {
    const kw = search.trim().toLowerCase()
    // 先用完整任务集合计算自动组名，保证公共前缀不会因搜索后只剩一条任务而变化；
    // 搜索只过滤组内展示项，不参与分组名称计算。
    if (!kw) return allGroups
    return allGroups
      .map(group => ({
        ...group,
        members: group.members.filter(({ task }) =>
          (task.audioMeta?.title || '').toLowerCase().includes(kw)
        ),
      }))
      .filter(group => group.members.length > 0)
  }, [allGroups, search])

  const gestures = useHistoryGestures({
    enabled:
      editing &&
      !saveBlocked &&
      !interactionBlocked &&
      !creating &&
      !renameTarget &&
      !moveSelection &&
      !confirmation,
    groups: allGroups,
    selectedIds,
    collapsed,
    onSelection: ids => {
      if (editing) onReplaceSelection(ids)
    },
    onExpand: id =>
      setCollapsed(prev => {
        const next = new Set(prev)
        next.delete(id)
        return next
      }),
    onDrop: (ids, target) => {
      void saveEdit(() => {
        const moved = moveTasks(ids, target)
        if (moved) onReplaceSelection(ids)
        return moved
      }, `已移动 ${ids.length} 条记录并保存顺序`)
    },
  })
  const dropTarget = gestures.visual?.target
  const navigationBlocked = !!(
    editing ||
    interactionBlocked ||
    creating ||
    renameTarget ||
    moveSelection ||
    confirmation ||
    deleting ||
    gestures.visual
  )
  useLayoutEffect(() => {
    onNavigationContextChange?.({ search, blocked: navigationBlocked })
  }, [onNavigationContextChange, search, navigationBlocked])

  // 只定位选中变化，不干扰用户之后手动收起分组；搜索不匹配时不清除搜索。
  const previousSelection = useRef<string | null>(null)
  const selectedGroupId = view.find(g => g.members.some(m => m.task.id === selectedId))?.id
  useLayoutEffect(() => {
    if (previousSelection.current === selectedId || editing) return
    previousSelection.current = selectedId
    if (!selectedGroupId) return
    setCollapsed(previous => {
      if (!previous.has(selectedGroupId)) return previous
      const next = new Set(previous)
      next.delete(selectedGroupId)
      return next
    })
    const frame = requestAnimationFrame(() => {
      const card = Array.from(document.querySelectorAll<HTMLElement>('[data-history-card]')).find(
        node => node.dataset.historyCard === selectedId
      )
      const viewport = card?.closest<HTMLElement>('[data-radix-scroll-area-viewport]')
      if (!card || !viewport || !viewport.getClientRects().length) return
      const box = card.getBoundingClientRect()
      const area = viewport.getBoundingClientRect()
      if (box.top < area.top) viewport.scrollTop += box.top - area.top
      else if (box.bottom > area.bottom) viewport.scrollTop += box.bottom - area.bottom
    })
    return () => cancelAnimationFrame(frame)
  }, [selectedId, selectedGroupId, editing])
  const displayGroups =
    gestures.visual?.kind === 'drag' && !view.some(group => group.id === UNGROUPED_ID)
      ? [...view, { id: UNGROUPED_ID, kind: 'ungrouped' as const, name: '未分组', members: [] }]
      : view

  const visibleIds = view
    .filter(group => !collapsed.has(group.id))
    .flatMap(group => group.members.map(member => member.task.id))
  const allVisibleSelected = visibleIds.length > 0 && visibleIds.every(id => selectedIds.has(id))
  const someVisibleSelected = visibleIds.some(id => selectedIds.has(id))
  const selectedTasks = tasks.filter(task => selectedIds.has(task.id))
  const pauseCount = selectedTasks.filter(task => canControlTask(task, 'pause')).length
  const resumeCount = selectedTasks.filter(task => canControlTask(task, 'resume')).length
  const handleTaskAction = (action: TaskControlAction, ids: string[]) => {
    if (interactionBlocked) return
    if (action !== 'pause' && saveBlocked) {
      toast.error('请先恢复本地保存；当前仍可暂停后台')
      return
    }
    if (onTaskAction) {
      onTaskAction(action, ids, visibleIds)
      return
    }
    // 未接入控制器时只报告错误，不能把删除所选降级成删除全部失败任务。
    toast.error('当前页面未连接任务控制，请使用完整生成历史页面')
  }

  const toggleCollapsed = (id: string) => {
    setCollapsed(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  /** 全选/取消全选本组当前搜索匹配的任务，导出资格单独判断。 */
  const toggleGroupMembers = (group: TaskGroup) => {
    onToggleTasks(group.members.map(member => member.task.id))
  }

  const submitCreate = () => {
    const name = newGroupName.trim()
    if (!name) return
    void saveEdit(() => {
      createGroup(name)
      setCreating(false)
      setNewGroupName('')
    }, `已创建分组并保存：${name}`)
  }

  const submitRename = () => {
    if (!renameTarget) return
    const name = renameValue.trim()
    if (!name) return
    void saveEdit(() => {
      renameGroup(renameTarget.id, name)
      setRenameTarget(null)
    }, '分组名称已保存')
  }

  const doMoveTask = () => {
    if (!moveSelection || !moveTarget) return
    const validIds = moveSelection.ids.filter(id => tasks.some(task => task.id === id))
    if (validIds.length === 0) {
      toast.error('所选任务已不存在')
      setMoveSelection(null)
      return
    }
    const targetName = autoGroups.find(group => group.id === moveTarget)?.name
    void saveEdit(() => {
      assignTasks(validIds, moveTarget === '__default__' ? null : moveTarget, targetName)
      if (moveSelection.bulk) onClearSelection()
      setMoveSelection(null)
      setMoveTarget(undefined)
    }, `已移动 ${validIds.length} 个任务并保存`)
  }

  const groupMenu = (g: TaskGroup) => {
    const courses = (
      isDesktopWorkspace ? g.members : g.members.filter(member => member.task.status === 'SUCCESS')
    ).map(member => ({ id: member.task.id, title: member.label }))
    const items: MenuProps['items'] = isDesktopWorkspace ? [
      {
        key: 'learning',
        label: '开始学习',
        disabled: interactionBlocked || !onStartLearning || courses.length === 0,
        onClick: () => onStartLearning?.({ groupId: g.id, groupName: g.name, courses }),
      },
    ] : []
    if (!editing) return { items }
    if (g.kind !== 'ungrouped')
      items.push({
        key: 'rename',
        label: '重命名',
        onClick: () => {
          setRenameTarget(g)
          setRenameValue(g.name)
        },
      })
    items.push({
      key: 'reset-order',
      label: '恢复默认排序',
      disabled: saveBlocked || !Object.prototype.hasOwnProperty.call(groupOrder, g.id),
      onClick: () => {
        void saveEdit(() => resetGroupOrder(g.id), '已恢复默认排序')
      },
    })
    if (g.kind === 'manual') {
      items.push({
        key: 'delete',
        label: '删除分组（成员回到默认）',
        danger: true,
        onClick: () => setConfirmation({ kind: 'group', id: g.id, name: g.name }),
      })
    } else if (g.kind === 'auto') {
      items.push({
        key: 'ungroup-all',
        label: '解散（本组全部移到未分组）',
        danger: true,
        onClick: () => setConfirmation({ kind: 'dissolve', id: g.id, name: g.name }),
      })
    }
    return { items }
  }

  const confirmRemoval = async () => {
    if (!confirmation || deleting) return
    setDeleting(true)
    try {
      assertPersistenceWritable()
      if (confirmation.kind === 'task') await removeTask(confirmation.id)
      else if (confirmation.kind === 'group') deleteGroup(confirmation.id)
      else {
        const members = allGroups.find(group => group.id === confirmation.id)?.members || []
        assignTasks(
          members.map(member => member.task.id),
          UNGROUPED_ID
        )
      }
      await flushTaskPersistence()
      toast.success(confirmation.kind === 'task' ? '记录已删除并保存' : '分组调整已保存')
      setConfirmation(null)
    } catch (error) {
      toast.error(`删除失败：${error instanceof Error ? error.message : String(error)}`)
    } finally {
      setDeleting(false)
    }
  }

  const statusBadge = (t: Task) => {
    const s = String(t.status)
    // 状态胶囊：宽度自适应内容 + 强制单行，避免“已完成/进行中”在窄盒里折成两行
    const badgeBase =
      'inline-flex items-center whitespace-nowrap rounded px-1.5 py-0.5 text-xs text-white'
    const reasons =
      t.queue?.pause_reasons?.map(item => item.message).join('；') ||
      t.queue?.reason?.message ||
      t.message
    const reason = [
      t.queue?.phase
        ? `${t.queue.control_state === 'pausing' ? '当前' : '最近'}阶段：${t.queue.phase}`
        : '',
      reasons,
    ]
      .filter(Boolean)
      .join('；')
    if (s === 'CANCELLED')
      return (
        <Tooltip title={t.message || '任务已取消'}>
          <div className={`${badgeBase} bg-neutral-500`}>已取消</div>
        </Tooltip>
      )
    if (s === 'INTERRUPTED')
      return (
        <Tooltip title={t.message || '点击继续复用已保存阶段'}>
          <div className={`${badgeBase} bg-amber-600`}>已中断</div>
        </Tooltip>
      )
    if (s === 'PAUSING')
      return (
        <Tooltip title={reason || '当前阶段结束后暂停并释放名额'}>
          <div className={`${badgeBase} bg-amber-600`}>暂停中</div>
        </Tooltip>
      )
    if (s === 'PAUSED')
      return (
        <Tooltip title={reason || '任务已暂停'}>
          <div className={`${badgeBase} bg-amber-600`}>已暂停</div>
        </Tooltip>
      )
    if (
      s === 'SUCCESS' &&
      t.completion?.status === 'partial' &&
      t.queue?.active_kind === 'repair' &&
      ['paused', 'pausing', 'interrupted'].includes(t.queue.control_state || '')
    )
      return (
        <Tooltip title={reason || t.repair?.message || '补图等待继续'}>
          <div className={`${badgeBase} bg-amber-600`}>
            {t.queue.control_state === 'pausing'
              ? '补图暂停中'
              : t.queue.control_state === 'interrupted'
                ? '补图中断'
                : '补图暂停'}
          </div>
        </Tooltip>
      )
    if (s === 'SUCCESS' && t.completion?.status === 'partial')
      return (
        <Tooltip
          title={`文字已生成，缺少 ${t.completion.failed} 张图片；${t.repair?.message || '等待补图'}`}
        >
          <div className={`${badgeBase} bg-amber-600`}>不完整</div>
        </Tooltip>
      )
    if (s === 'PENDING' && isSourceOnlyTask(t))
      return (
        <Tooltip title="来源待处理，可重新生成并追加版本">
          <div className={`${badgeBase} bg-neutral-500`}>来源待处理</div>
        </Tooltip>
      )
    if (s === 'PENDING' && t.queue?.paused)
      return (
        <Tooltip title={t.queue.reason?.message || '等待媒体环境恢复'}>
          <div className={`${badgeBase} bg-amber-600`}>已暂停</div>
        </Tooltip>
      )
    if (s === 'PENDING') return <div className={`${badgeBase} bg-neutral-500`}>排队中</div>
    if (s === 'SUCCESS') return <div className={`${badgeBase} bg-primary`}>已完成</div>
    if (s !== 'SUCCESS' && s !== 'FAILED' && s !== 'FAILD')
      return <div className={`${badgeBase} bg-green-500`}>进行中</div>
    return <div className={`${badgeBase} bg-red-500`}>失败</div>
  }

  const renderTrashButton = () =>
    onOpenTrash ? (
      <Button
        type="button"
        variant="outline"
        aria-label="打开回收站"
        title="打开回收站"
        className="h-auto px-2 py-1.5 text-xs whitespace-normal"
        onClick={onOpenTrash}
      >
        <Trash2 className="mr-1 h-4 w-4" /> 回收站
      </Button>
    ) : null

  return (
    <div className="flex min-h-full min-w-0 flex-col" data-history-mode={editing ? 'edit' : 'view'}>
      <div className="mb-2 flex items-center justify-between gap-2">
        <span className="text-sm font-medium">{editing ? '编辑历史' : '浏览笔记'}</span>
        <Button
          type="button"
          variant="outline"
          className="h-7 px-2 text-xs"
          disabled={interactionBlocked}
          onClick={() => {
            setEditing(prev => !prev)
            onClearSelection()
          }}
        >
          {!editing && <Pencil className="mr-1 h-3 w-3" />}
          {editing ? '结束编辑' : '编辑'}
        </Button>
      </div>
      {/* 搜索 */}
      <div className="mb-2">
        <input
          type="text"
          placeholder="搜索笔记标题..."
          className="focus:border-primary w-full rounded border border-neutral-300 px-3 py-1 text-sm outline-none"
          value={search}
          disabled={interactionBlocked}
          onChange={e => setSearch(e.target.value)}
        />
      </div>

      {/* 管理操作只在编辑模式集中展示。 */}
      {isDesktopWorkspace && editing && onStartLearning && (
        <Button
          type="button"
          variant="outline"
          className="mb-2 h-8 text-xs"
          disabled={interactionBlocked || !selectedTasks.length}
          onClick={() =>
            onStartLearning({
              groupId: '__selection__',
              groupName: '所选笔记',
              courses: selectedTasks.map(task => ({
                id: task.id,
                title: task.audioMeta?.title || '未命名笔记',
              })),
            })
          }
        >
          学习所选（{selectedTasks.length}）
        </Button>
      )}
      {editing && (
        <>
          <p className="mb-2 text-xs text-neutral-500">点击选择 · 长按框选 · 拖动右侧手柄移动</p>
          <div className="mb-1 flex flex-wrap items-center gap-2 text-xs text-neutral-500">
            <label className="flex cursor-pointer items-center gap-1.5">
              <Checkbox
                checked={allVisibleSelected ? true : someVisibleSelected ? 'indeterminate' : false}
                disabled={interactionBlocked || visibleIds.length === 0}
                onCheckedChange={() => onToggleTasks(visibleIds)}
              />
              全选当前可见（{visibleIds.length}）
            </label>
            <span className="ml-auto">
              已选 {selectedCount} · 可导出 {exportableCount} · 可暂停 {pauseCount} · 可继续{' '}
              {resumeCount}
            </span>
          </div>
          <div className="mb-2 grid grid-cols-2 gap-1.5">
            {/* 不做“无声禁用”：未勾选时点击由 handler toast 提示；导出中则显示进行态并禁用 */}
            <Button
              type="button"
              disabled={exporting || interactionBlocked}
              onClick={onExportSelected}
              className="h-auto flex-1 px-2 py-1.5 text-xs whitespace-normal"
            >
              {exporting ? '导出中…' : `导出 Markdown（${exportableCount}）`}
            </Button>
            <Button
              type="button"
              className="h-auto flex-1 px-2 py-1.5 text-xs whitespace-normal"
              disabled={interactionBlocked}
              onClick={() => {
                const ids = tasks.filter(task => selectedIds.has(task.id)).map(task => task.id)
                if (ids.length === 0) {
                  toast.error('请先勾选要移动的任务')
                  return
                }
                setMoveSelection({ ids, bulk: true })
                setMoveTarget(undefined)
              }}
            >
              移动到分组（{selectedCount}）
            </Button>
            <Button
              type="button"
              variant="outline"
              className="h-auto flex-1 px-2 py-1.5 text-xs whitespace-normal"
              onClick={() => setCreating(true)}
              disabled={interactionBlocked || saveBlocked}
            >
              <FolderPlus className="mr-1 h-4 w-4" /> 新建分组
            </Button>
            <Button
              type="button"
              variant={failedTotal > 0 ? 'destructive' : 'outline'}
              disabled={interactionBlocked || saveBlocked || failedTotal === 0}
              onClick={() => {
                if (!onTaskAction && onDeleteFailed) {
                  onDeleteFailed()
                  return
                }
                handleTaskAction(
                  'cancel',
                  tasks
                    .filter(task => ['FAILED', 'FAILD'].includes(task.status))
                    .map(task => task.id)
                )
              }}
              className="h-auto flex-1 px-2 py-1.5 text-xs whitespace-normal"
            >
              删除失败任务（{failedTotal}）
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={interactionBlocked || saveBlocked || selectedCount === 0}
              className="h-auto px-2 py-1.5 text-xs whitespace-normal"
              onClick={() =>
                handleTaskAction(
                  'cancel',
                  selectedTasks.map(task => task.id)
                )
              }
            >
              删除所选（{selectedCount}）
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={interactionBlocked || pauseCount === 0}
              className="h-auto px-2 py-1.5 text-xs whitespace-normal"
              onClick={() =>
                handleTaskAction(
                  'pause',
                  selectedTasks.map(task => task.id)
                )
              }
            >
              暂停所选（{pauseCount}）
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={interactionBlocked || saveBlocked || resumeCount === 0}
              className="h-auto px-2 py-1.5 text-xs whitespace-normal"
              onClick={() =>
                handleTaskAction(
                  'resume',
                  selectedTasks.map(task => task.id)
                )
              }
            >
              继续所选（{resumeCount}）
            </Button>
            {renderTrashButton()}
          </div>
        </>
      )}

      {/* 分组区 */}
      <div
        data-history-list=""
        ref={gestures.rootRef}
        onClickCapture={gestures.onClickCapture}
        onDragStart={event => event.preventDefault()}
        className={`min-h-16 min-w-0 ${view.length === 0 ? 'flex flex-1 items-center justify-center' : ''} ${editing ? 'select-none' : ''}`}
      >
        {view.length === 0 && (
          <div
            className="px-3 py-8 text-center"
            data-history-empty={search.trim() ? 'search' : 'history'}
            role="status"
          >
            <FileText className="mx-auto mb-2 h-8 w-8 text-neutral-300" aria-hidden="true" />
            <p className="text-sm text-neutral-500">
              {search.trim() ? '未找到匹配的笔记' : '暂无记录'}
            </p>
          </div>
        )}

        {displayGroups.map(g => {
          const isCollapsed = collapsed.has(g.id)
          const groupIds = g.members.map(member => member.task.id)
          const groupChecked = groupIds.length > 0 && groupIds.every(id => selectedIds.has(id))
          const groupIndeterminate = !groupChecked && groupIds.some(id => selectedIds.has(id))
          return (
            <div
              key={g.id}
              className="mb-1 rounded-md border border-neutral-100"
              data-history-group={g.id}
            >
              {/* 组头 */}
              <div
                data-drop-group={g.id}
                className={`flex items-center gap-1 border-b border-neutral-100 px-1 py-1 ${dropTarget?.groupId === g.id && !dropTarget.anchorId ? 'bg-blue-100 ring-1 ring-blue-400' : ''}`}
              >
                {/* 组头全选包含所有状态；导出仍只取已完成任务。 */}
                {editing && (
                  <span
                    onClick={e => e.stopPropagation()}
                    className="flex shrink-0 items-center pl-0.5"
                  >
                    <AntCheckbox
                      disabled={interactionBlocked || groupIds.length === 0}
                      checked={groupChecked}
                      indeterminate={groupIndeterminate}
                      onChange={() => toggleGroupMembers(g)}
                      aria-label="全选本组任务"
                    />
                  </span>
                )}
                <button
                  type="button"
                  className="flex min-w-0 flex-1 items-center gap-1 text-left text-sm"
                  disabled={interactionBlocked}
                  onClick={() => toggleCollapsed(g.id)}
                >
                  {isCollapsed ? (
                    <ChevronRight className="h-4 w-4 shrink-0 text-neutral-400" />
                  ) : (
                    <ChevronDown className="h-4 w-4 shrink-0 text-neutral-400" />
                  )}
                  <Tooltip title={g.name}>
                    <span className="min-w-0 font-medium break-words text-neutral-800">
                      {truncate10(g.name)}
                    </span>
                  </Tooltip>
                  <span className="ml-1 shrink-0 text-xs text-neutral-400">
                    {g.kind === 'auto' ? '合集' : g.kind === 'ungrouped' ? '未分组' : '分组'}·
                    {g.members.length}
                  </span>
                </button>
                {(editing || onStartLearning) && (
                  <Dropdown menu={groupMenu(g)} trigger={['click']}>
                    <Button
                      type="button"
                      variant="ghost"
                      className="h-6 w-6 px-0"
                      aria-label={`管理分组 ${g.name}`}
                    >
                      <MoreVertical className="h-4 w-4 text-neutral-400" />
                    </Button>
                  </Dropdown>
                )}
              </div>

              {!isCollapsed && (
                <div className="flex flex-col gap-1.5 p-1">
                  {g.members.length === 0 && (
                    <div
                      data-drop-empty={g.id}
                      className="rounded border border-dashed px-2 py-4 text-center text-xs text-neutral-400"
                    >
                      {gestures.visual?.kind === 'drag' ? '拖到这里放在组末尾' : '暂无记录'}
                    </div>
                  )}
                  {g.members.map(({ task, label }) => {
                    return (
                      <div
                        key={task.id}
                        data-history-card={task.id}
                        data-group-id={g.id}
                        onClick={() => {
                          if (!interactionBlocked) {
                            if (editing) onToggleTask(task.id)
                            else onSelect(task.id)
                          }
                        }}
                        className={[
                          'flex cursor-pointer flex-col rounded-md border border-neutral-100 px-2 py-1.5',
                          (editing ? selectedIds.has(task.id) : selectedId === task.id) &&
                            'border-primary bg-primary-light',
                          gestures.visual?.ids.includes(task.id) &&
                            gestures.visual.kind === 'drag' &&
                            'opacity-40',
                          dropTarget?.anchorId === task.id &&
                            (dropTarget.side === 'before'
                              ? 'border-t-2 border-t-blue-500'
                              : 'border-b-2 border-b-blue-500'),
                        ].join(' ')}
                      >
                        <div className="flex min-w-0 items-center gap-2">
                          {editing && (
                            <span
                              onClick={e => e.stopPropagation()}
                              data-history-control
                              className="shrink-0"
                            >
                              <Checkbox
                                disabled={interactionBlocked}
                                checked={selectedIds.has(task.id)}
                                onCheckedChange={() => onToggleTask(task.id)}
                              />
                            </span>
                          )}
                          <span className="shrink-0">
                            <Cover task={task} baseURL={baseURL} />
                          </span>
                          <Tooltip title={label}>
                            <span
                              data-history-title
                              className="w-0 min-w-0 flex-1 truncate text-sm text-neutral-800"
                            >
                              {label}
                            </span>
                          </Tooltip>
                          <span
                            onClick={e => e.stopPropagation()}
                            className="flex shrink-0 items-center gap-1"
                          >
                            {statusBadge(task)}
                            {editing && (
                              <>
                                <Dropdown
                                  trigger={['click']}
                                  menu={{
                                    items: [
                                      ...(isDesktopWorkspace && onStartLearning
                                        ? [
                                            {
                                              key: 'learning',
                                              label: '开始学习',
                                              disabled: interactionBlocked,
                                              onClick: () =>
                                                onStartLearning({
                                                  groupId: g.id,
                                                  groupName: g.name,
                                                  courses: [
                                                    {
                                                      id: task.id,
                                                      title: task.audioMeta?.title || '未命名笔记',
                                                    },
                                                  ],
                                                }),
                                            },
                                          ]
                                        : []),
                                      {
                                        key: 'move',
                                        label: '移动到分组',
                                        disabled: interactionBlocked,
                                        onClick: () => {
                                          setMoveSelection({ ids: [task.id], bulk: false })
                                          setMoveTarget(assignments[task.id] || undefined)
                                        },
                                      },
                                      {
                                        key: 'pause',
                                        label: '暂停任务',
                                        disabled:
                                          interactionBlocked || !canControlTask(task, 'pause'),
                                        onClick: () => handleTaskAction('pause', [task.id]),
                                      },
                                      {
                                        key: 'resume',
                                        label: '继续任务',
                                        disabled:
                                          interactionBlocked || !canControlTask(task, 'resume'),
                                        onClick: () => handleTaskAction('resume', [task.id]),
                                      },
                                      {
                                        key: 'delete',
                                        label: '删除记录',
                                        danger: true,
                                        disabled: interactionBlocked,
                                        onClick: () => handleTaskAction('cancel', [task.id]),
                                      },
                                    ],
                                  }}
                                >
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    className="h-6 w-6 px-0"
                                    aria-label={`记录操作 ${label}`}
                                    disabled={interactionBlocked}
                                  >
                                    <MoreVertical className="h-3.5 w-3.5" />
                                  </Button>
                                </Dropdown>
                                <button
                                  type="button"
                                  data-drag-handle={task.id}
                                  aria-label={`拖动 ${label}`}
                                  title="拖动以排序或移动到其他分组"
                                  className="flex h-7 w-6 cursor-grab touch-none items-center justify-center rounded text-neutral-400 hover:bg-neutral-100 active:cursor-grabbing"
                                >
                                  <GripVertical className="h-4 w-4" />
                                </button>
                              </>
                            )}
                          </span>
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          )
        })}
      </div>

      {gestures.visual &&
        createPortal(
          <div className="pointer-events-none fixed inset-0 z-[2000]" aria-hidden>
            {gestures.visual.kind === 'box' && gestures.visual.box && (
              <div
                className="fixed border border-blue-500 bg-blue-400/20"
                style={gestures.visual.box}
              />
            )}
            {gestures.visual.kind === 'drag' && (
              <div
                className="fixed max-w-60 rounded-lg border border-blue-200 bg-white px-3 py-2 text-xs shadow-lg"
                style={{
                  left: Math.max(8, Math.min(gestures.visual.x + 16, window.innerWidth - 248)),
                  top: Math.max(8, Math.min(gestures.visual.y + 16, window.innerHeight - 90)),
                }}
              >
                <div className="font-medium">
                  移动 {gestures.visual.ids.length} 条
                  {gestures.visual.hiddenCount > 0
                    ? `（含 ${gestures.visual.hiddenCount} 条不可见）`
                    : ''}
                </div>
                <div className="mt-1 break-words text-neutral-500">
                  {dropTarget
                    ? `${truncate10(allGroups.find(group => group.id === dropTarget.groupId)?.name || '未分组')} · ${dropTarget.anchorId ? (dropTarget.side === 'before' ? '记录之前' : '记录之后') : '组末尾'}`
                    : '移到组头或记录间放置 · Esc 取消'}
                </div>
              </div>
            )}
          </div>,
          document.body
        )}

      <Modal
        title={confirmation?.kind === 'task' ? '删除记录' : '确认分组调整'}
        open={confirmation !== null}
        okText="确认"
        cancelText="取消"
        confirmLoading={deleting}
        okButtonProps={{ danger: true }}
        onOk={confirmRemoval}
        onCancel={() => {
          if (!deleting) setConfirmation(null)
        }}
      >
        <p className="break-words">
          {confirmation?.kind === 'task'
            ? `将删除「${confirmation.name}」及对应任务数据，此操作不能撤销。`
            : confirmation?.kind === 'group'
              ? `删除「${confirmation.name}」分组，成员将回到默认分组或未分组。`
              : `将「${confirmation?.name}」的全部笔记移到未分组。`}
        </p>
      </Modal>

      {/* 新建分组 */}
      <Modal
        title="新建分组"
        open={creating}
        okText="创建"
        cancelText="取消"
        onOk={submitCreate}
        onCancel={() => {
          setCreating(false)
          setNewGroupName('')
        }}
        width={420}
      >
        <Input
          autoFocus
          placeholder="分组名称"
          value={newGroupName}
          onChange={e => setNewGroupName(e.target.value)}
          onPressEnter={submitCreate}
        />
      </Modal>

      {/* 重命名 */}
      <Modal
        title="重命名"
        open={renameTarget !== null}
        okText="保存"
        cancelText="取消"
        onOk={submitRename}
        onCancel={() => setRenameTarget(null)}
        width={420}
      >
        <Input
          autoFocus
          placeholder="分组名称"
          value={renameValue}
          onChange={e => setRenameValue(e.target.value)}
          onPressEnter={submitRename}
        />
      </Modal>

      {/* 移动任务到分组 */}
      <Modal
        title={moveSelection?.bulk ? `移动 ${moveSelection.ids.length} 个任务到分组` : '移动到分组'}
        open={moveSelection !== null}
        okText="移动"
        cancelText="取消"
        onOk={doMoveTask}
        okButtonProps={{ disabled: !moveTarget }}
        onCancel={() => {
          setMoveSelection(null)
          setMoveTarget(undefined)
        }}
        width={420}
      >
        <Select
          style={{ width: '100%' }}
          value={moveTarget}
          placeholder="请选择目标分组"
          onChange={setMoveTarget}
          options={[
            { label: '默认（按合集自动分组）', value: '__default__' },
            { label: '未分组', value: UNGROUPED_ID },
            ...autoGroups.map(group => ({
              label: <span title={group.name}>{truncate10(group.name)} · 合集</span>,
              value: group.id,
            })),
            ...manualGroups.map(g => ({ label: g.name || '未命名分组', value: g.id })),
          ]}
        />
      </Modal>
    </div>
  )
}

export default NoteGroups
