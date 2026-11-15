import { useEffect, useRef, useState } from 'react'
import { Modal, Button } from 'antd'
import toast from 'react-hot-toast'
import { useTaskStore } from '@/store/taskStore'
import { controlTasks, getTaskControlSnapshots } from '@/services/note'
import { flushTaskPersistence } from '@/store/taskStore/persistence'
import { persistenceBlocked } from '@/store/persistenceStatus'
import type { TaskControlAction, TaskControlItemResult } from '@/services/taskControlTypes'
import { lockTaskActions, operationCounts } from '../utils/taskControl'
import { isProjectDesktop } from '@/utils/apiBase'
import { isNoteRepository } from '@/store/noteRepository'
import {
  failedActionTargets,
  performTaskControl,
  prepareActionTargets,
  type HistoryActionTarget,
} from '../utils/runTaskControl'

const actionNames = { cancel: '删除', pause: '暂停', resume: '继续' }
interface Operation {
  action: TaskControlAction
  targets: HistoryActionTarget[]
  hidden: number
  release: () => void
  preparing: boolean
  performing: boolean
}

export function useHistoryTaskActions(onRemoved: (ids: string[]) => void) {
  const active = useRef<Operation | null>(null)
  const mounted = useRef(true)
  const [dialog, setDialog] = useState<Operation | null>(null)
  const [progress, setProgress] = useState<{ text: string; done: number; total: number } | null>(
    null
  )
  const [result, setResult] = useState<{
    operation: Operation
    rows: TaskControlItemResult[]
  } | null>(null)

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      if (active.current && !active.current.performing) active.current.release()
    }
  }, [])

  const end = (operation: Operation) => {
    operation.release()
    if (active.current !== operation) return
    active.current = null
    if (mounted.current) setProgress(null)
  }
  const showProgress = (operation: Operation, text: string, done: number, total: number) => {
    if (mounted.current && active.current === operation) setProgress({ text, done, total })
  }

  const perform = async (operation: Operation) => {
    if (active.current !== operation || operation.preparing || operation.performing) return
    operation.performing = true
    if (mounted.current) setDialog(null)
    try {
      showProgress(
        operation,
        `正在登记${actionNames[operation.action]}`,
        0,
        operation.targets.length
      )
      const projectTrash = (isProjectDesktop || isNoteRepository) && operation.action === 'cancel'
      let rows = projectTrash ? await (await import('@/store/taskStore/taskTrash')).recycleTasks(
        operation.targets.filter(target => !target.issue), true
      ) : await performTaskControl(
        operation.action,
        operation.targets,
        async (action, targets) => (await controlTasks(action, targets)).results,
        (done, total) =>
          showProgress(operation, `正在登记${actionNames[operation.action]}`, done, total)
      )
      if (projectTrash) rows.push(...operation.targets.filter(target => target.issue).map(target => ({
        task_id: target.task_id, generation: target.generation, status: 'failed' as const, message: target.issue!,
      })))
      useTaskStore.getState().applyControlResults(rows)
      if (operation.action !== 'cancel') {
        try { await flushTaskPersistence() }
        catch (error) { rows = rows.map(row => row.status === 'success' ? { ...row, status: 'failed',
          message: `后台${actionNames[operation.action]}已受理，保存待确认；请重试保存：${error instanceof Error ? error.message : String(error)}` } : row) }
      }
      if (operation.action === 'cancel' && !projectTrash) {
        const confirmed = rows.filter(row => row.status === 'success')
        showProgress(operation, '正在清理并保存本地历史', 0, confirmed.length)
        const local = await useTaskStore.getState().removeTasksLocal(confirmed)
        const byId = new Map(local.map(row => [row.task_id, row]))
        rows = rows.map(row =>
          row.status === 'success'
            ? byId.get(row.task_id) || {
                ...row,
                status: 'failed',
                message: '后台已取消，但本地没有完成确认，请重试失败项',
              }
            : row
        )
        if (mounted.current) {
          const existing = new Set(useTaskStore.getState().tasks.map(task => task.id))
          onRemoved(
            operation.targets
              .filter(target => !existing.has(target.task_id))
              .map(target => target.task_id)
          )
        }
      }
      if (projectTrash && mounted.current) {
        const existing = new Set(useTaskStore.getState().tasks.map(task => task.id))
        onRemoved(operation.targets.filter(target => !existing.has(target.task_id)).map(target => target.task_id))
      }
      if (mounted.current) setResult({ operation, rows })
    } catch (error) {
      if (mounted.current)
        setResult({
          operation,
          rows: operation.targets.map(target => ({
            task_id: target.task_id,
            generation: target.generation,
            status: 'failed',
            message: `操作没有完成全部确认：${error instanceof Error ? error.message : String(error)}`,
          })),
        })
    } finally {
      end(operation)
    }
  }

  const begin = async (
    action: TaskControlAction,
    ids: string[],
    hidden = 0,
    fallback?: HistoryActionTarget[],
    refresh = false,
    visibleIds?: string[]
  ) => {
    if (action !== 'pause' && persistenceBlocked()) { toast.error('请先恢复本地存储，当前仍可暂停后台'); return }
    if (active.current) {
      toast('正在执行编辑操作，请稍候')
      return
    }
    const state = useTaskStore.getState()
    const previous = new Map((fallback || []).map(target => [target.task_id, target]))
    const targets: HistoryActionTarget[] = [...new Set(ids)].flatMap(id => {
      const task = state.tasks.find(item => item.id === id)
      return task
        ? [
            {
              task_id: id,
              generation: task.generation,
              name: task.audioMeta?.title || task.formData.video_url || id,
              hidden: visibleIds ? !visibleIds.includes(id) : previous.get(id)?.hidden,
            },
          ]
        : previous.has(id)
          ? [previous.get(id)!]
          : []
    })
    if (!targets.length) {
      toast('请先选择仍存在的任务')
      return
    }
    const release = lockTaskActions(targets.map(target => target.task_id))
    if (!release) {
      toast.error('所选任务已有其他编辑操作')
      return
    }
    const operation: Operation = {
      action,
      targets,
      hidden,
      release,
      preparing: true,
      performing: false,
    }
    active.current = operation
    setResult(null)
    if (action === 'cancel') setDialog(operation)
    showProgress(operation, '正在核对任务代次', 0, targets.length)
    try {
      operation.targets = await prepareActionTargets(
        targets,
        async selected => (await getTaskControlSnapshots(selected)).results,
        (done, total) => showProgress(operation, '正在核对任务代次', done, total),
        refresh
      )
      operation.preparing = false
      if (!mounted.current || active.current !== operation) {
        release()
        return
      }
      if (
        action === 'cancel' ||
        operation.targets.some(target => target.changedFrom !== undefined)
      ) {
        setDialog({ ...operation })
        setProgress(null)
      } else await perform(operation)
    } catch (error) {
      end(operation)
      if (mounted.current) {
        setDialog(null)
        toast.error(`核对任务失败：${String(error)}`)
      }
    }
  }

  const cancelDialog = () => {
    const operation = active.current
    if (operation?.performing) return
    if (operation) end(operation)
    setDialog(null)
  }
  const counts = result ? operationCounts(result.rows) : null
  const names = new Map(result?.operation.targets.map(target => [target.task_id, target.name]))
  const dialogTargets = active.current?.targets || dialog?.targets || []
  const activeCount = dialogTargets.filter(
    target =>
      target.queue?.can_pause ||
      target.queue?.can_resume ||
      ['queued', 'running', 'interrupted'].includes(target.queue?.state || '')
  ).length
  const nodes = (
    <>
      {progress && (
        <div
          role="status"
          className="rounded-md border border-blue-200 bg-blue-50 px-3 py-2 text-sm text-blue-800"
        >
          {progress.text} · {progress.done}/{progress.total}
        </div>
      )}
      <Modal
        title={dialog ? `确认${actionNames[dialog.action]} ${dialogTargets.length} 个任务` : ''}
        open={dialog !== null}
        onCancel={cancelDialog}
        onOk={() => {
          const operation = active.current
          if (operation) void perform(operation)
        }}
        okText={dialog?.action === 'cancel' ? '确认删除所列记录' : '按新核对的代次操作'}
        cancelText="取消"
        okButtonProps={{
          danger: dialog?.action === 'cancel',
          disabled: !!active.current?.preparing,
        }}
        width={620}
      >
        {dialog && (
          <div className="space-y-3 text-sm">
            <p>
              共 {dialogTargets.length} 个，活动任务 {activeCount}{' '}
              个；包含当前搜索或折叠后隐藏的已选项 {dialog.hidden} 个。
            </p>
            {dialog.action === 'cancel' && (
              <p className="rounded bg-amber-50 p-2 text-amber-800">
                {isProjectDesktop || isNoteRepository ? '移入回收站并保留30天，可恢复笔记版本、阅读位置和问答记录。'
                  : '取消任务，清除列表中的版本、分组归属和阅读位置；本机文件与问答记录保留。'}
              </p>
            )}
            {active.current?.preparing && <p>正在核对后台代次，尚未发出操作请求…</p>}
            <div className="max-h-72 space-y-2 overflow-y-auto">
              {dialogTargets.map(target => (
                <div
                  key={target.task_id}
                  className="rounded border p-2 [overflow-wrap:anywhere] break-words"
                >
                  <div>{target.name}</div>
                  {target.changedFrom !== undefined && (
                    <div className="text-amber-700">
                      生成代次从 {target.changedFrom} 变为 {target.generation}，请再次核对。
                    </div>
                  )}
                  {target.issue && (
                    <div className="text-red-600">{target.issue}（已跳过）</div>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}
      </Modal>
      <Modal
        title={result ? `${actionNames[result.operation.action]}结果` : '操作结果'}
        open={result !== null}
        onCancel={() => setResult(null)}
        footer={null}
        width={620}
      >
        {result && counts && (
          <div className="space-y-3 text-sm">
            <div className="flex flex-wrap gap-x-4 gap-y-1 rounded border bg-neutral-50 p-2">
              <span>共 {result.rows.length} 个</span>
              <span className="text-green-600">成功 {counts.success} 个</span>
              <span className="text-red-600">失败 {counts.failed} 个</span>
              <span className="text-neutral-500">跳过 {counts.skipped} 个</span>
            </div>
            {result.operation.action !== 'cancel' && (
              <p>
                暂停请求已受理，运行中的任务将在当前阶段结束后暂停。
              </p>
            )}
            <div className="max-h-80 space-y-2 overflow-y-auto">
              {result.rows
                .filter(row => row.status !== 'success')
                .map(row => (
                  <div
                    key={row.task_id}
                    className="rounded border p-2 [overflow-wrap:anywhere] break-words"
                  >
                    <div>{names.get(row.task_id) || row.task_id}</div>
                    <div className={row.status === 'failed' ? 'text-red-600' : 'text-neutral-500'}>
                      {row.status === 'failed' ? '失败' : '跳过'}：{row.message}
                    </div>
                  </div>
                ))}
            </div>
            {counts.failed > 0 && (
              <Button
                onClick={() => {
                  const failed = failedActionTargets(result.operation.targets, result.rows)
                  void begin(
                    result.operation.action,
                    failed.map(target => target.task_id),
                    failed.filter(target => target.hidden).length,
                    failed,
                    true
                  )
                }}
              >
                重新核对失败项（{counts.failed}）
              </Button>
            )}
          </div>
        )}
      </Modal>
    </>
  )
  return { begin, nodes, busy: !!progress, blocked: !!dialog || !!result || !!progress }
}
