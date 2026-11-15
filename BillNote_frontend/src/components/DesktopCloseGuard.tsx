import { useEffect, useRef, useState } from 'react'
import { Modal, Button } from 'antd'
import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'
import { setClosingPreparation, persistenceErrorMessage } from '@/store/persistenceStatus'
import { flushTaskPersistence } from '@/store/taskStore/persistence'
import { flushReadingPositions } from '@/store/readingPosition'
import { flushChatPersistence } from '@/store/chatStore/persistence'
import { reconcileTasksForClose } from '@/services/taskSyncCoordinator'
import { prepareLearningAgentClose, setLearningAgentClosing } from '@/store/learningAgentStore'
import { isDesktopWorkspace } from '@/utils/apiBase'
import { flushTaskTrash, setTaskTrashClosing } from '@/store/taskStore/taskTrash'
import { isNoteRepository } from '@/store/noteRepository'
import { freezeRepositoryReads, settleRepositoryPreparation, confirmRepositorySaved } from '@/store/noteRepository/close'

/** 全应用退出保护，设置页同样有效；原生层负责真正10秒超时和失联确认。 */
export default function DesktopCloseGuard() {
  const current = useRef<number | null>(null)
  const [attempt, setAttempt] = useState<number | null>(null)
  const [error, setError] = useState('')
  const [acting, setActing] = useState(false)
  useEffect(() => {
    if (!('__TAURI_INTERNALS__' in window)) return
    let disposed = false
    const unsubscribers: Array<() => void> = []
    const prepare = async (id: number) => {
      if (disposed) return
      current.current = id
      setAttempt(id)
      setError('')
      setActing(false)
      setTaskTrashClosing(true)
      setClosingPreparation(true)
      if (isDesktopWorkspace) setLearningAgentClosing(true)
      if (isNoteRepository) freezeRepositoryReads(true)
      let deadline: ReturnType<typeof setTimeout> | undefined
      let active = true
      const stillCurrent = () => { if (!active || disposed || current.current !== id) throw new Error('退出尝试已取消或换代') }
      try {
        const work = async () => {
          if (isDesktopWorkspace) await flushTaskTrash()
          stillCurrent()
          // 空闲课程暂停也需要图运行，必须先保存暂停，再封闭后端启动门禁。
          if (isDesktopWorkspace) await prepareLearningAgentClose()
          stillCurrent()
          await invoke('desktop_prepare_close', { attempt: id })
          stillCurrent()
          if (isNoteRepository) await settleRepositoryPreparation()
          stillCurrent()
          await reconcileTasksForClose()
          stillCurrent()
          if (isNoteRepository) {
            await Promise.all([flushReadingPositions(), Promise.resolve().then(flushChatPersistence)])
            stillCurrent()
            await flushTaskPersistence()
            await confirmRepositorySaved(stillCurrent)
          } else await Promise.all([flushTaskPersistence(), flushReadingPositions(), Promise.resolve().then(flushChatPersistence)])
          stillCurrent()
        }
        // 给前端失败确认的IPC预留时间，完整退出自动等待不超过原生10秒上限。
        await Promise.race([work(), new Promise<never>((_, reject) => {
          deadline = setTimeout(() => reject(new Error('退出准备等待超时，尚未确认全部数据保存')), 9500)
        })])
        stillCurrent()
        const accepted = await invoke<boolean>('desktop_finish_close', { attempt: id, discard: false })
        if (!accepted) throw new Error('保存确认已过期，请重试保存。')
      } catch (failure) {
        active = false
        if (disposed || current.current !== id) return
        if (isDesktopWorkspace) setLearningAgentClosing(true)
        try {
          const owner = await invoke<boolean>('desktop_close_failed', { attempt: id })
          if (!owner) { setAttempt(null); return }
          setError(persistenceErrorMessage(failure))
        } catch (reportFailure) { setError(`退出协调未完成：${persistenceErrorMessage(reportFailure)}`) }
      } finally { clearTimeout(deadline) }
    }
    void (async () => {
      const offRequested = await listen<number>('desktop-close-requested', event => { void prepare(event.payload) })
      if (disposed) { offRequested(); return }
      unsubscribers.push(offRequested)
      const offCancelled = await listen<number>('desktop-close-cancelled', event => {
        if (current.current !== event.payload) return
        current.current = null
        setAttempt(null)
        setError('')
        setActing(false)
        setClosingPreparation(false)
        if (isNoteRepository) freezeRepositoryReads(false)
        setTaskTrashClosing(false)
        setLearningAgentClosing(false)
        window.dispatchEvent(new Event('bilinote-task-control-changed'))
      })
      if (disposed) offCancelled()
      else unsubscribers.push(offCancelled)
    })().catch(failure => {
      console.error('退出保护监听未就绪，关闭时将由原生确认兜底：', failure)
    })
    return () => { disposed = true; for (const off of unsubscribers) off() }
  }, [])
  const act = async (kind: 'retry' | 'cancel' | 'discard') => {
    if (attempt === null || acting) return
    setActing(true)
    try {
      if (kind === 'discard') await invoke('desktop_finish_close', { attempt, discard: true })
      else await invoke(kind === 'retry' ? 'desktop_retry_close' : 'desktop_cancel_close', { attempt })
    } catch (failure) { setError(persistenceErrorMessage(failure)) }
    finally { setActing(false) }
  }
  return <Modal title={error ? '保存待确认' : '正在保存'} open={attempt !== null}
    closable={false} maskClosable={false} keyboard={false} footer={error ? <div className="flex flex-wrap justify-end gap-2">
      <Button disabled={acting} onClick={() => void act('retry')}>重试保存</Button>
      <Button disabled={acting} onClick={() => void act('cancel')}>取消退出</Button>
      <Button danger disabled={acting} onClick={() => void act('discard')}>放弃未保存并退出</Button>
    </div> : null}>
    {error ? <p className="break-words text-red-700">{error}</p>
      : <p>正在保存笔记、阅读位置和草稿，请稍候…</p>}
    <p className="mt-2 text-xs text-neutral-500">进行中的模型请求仍可能计费。</p>
  </Modal>
}
