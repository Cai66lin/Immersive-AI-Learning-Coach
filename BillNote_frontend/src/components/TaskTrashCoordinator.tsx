import { useEffect, useState } from 'react'
import { isProjectDesktop } from '@/utils/apiBase'
import { isNoteRepository } from '@/store/noteRepository'
import { maintainTrash } from '@/store/taskStore/taskTrash'
import { getPersistenceStatus } from '@/store/persistenceStatus'
import { usePersistenceStatus } from '@/hooks/usePersistenceStatus'

/** 仅应用活动期维护；不设置操作系统定时任务，不触发生成。 */
export default function TaskTrashCoordinator() {
  const [error, setError] = useState('')
  const persistence = usePersistenceStatus()
  useEffect(() => {
    if (!isProjectDesktop && !isNoteRepository) return
    let disposed = false
    let running = false
    const update = async () => {
      if (getPersistenceStatus().closing || running || document.visibilityState === 'hidden') return
      running = true
      try { await maintainTrash(); if (!disposed) setError('') }
      catch { if (!disposed) setError('回收维护尚未完成；历史与恢复资料保留，请在回收站重试。') }
      finally { running = false }
    }
    void update()
    const timer = setInterval(() => void update(), 60000)
    window.addEventListener('bilinote-trash-retry', update)
    return () => { disposed = true; clearInterval(timer); window.removeEventListener('bilinote-trash-retry', update) }
  }, [])
  return error && !persistence.closing ? <div role="status" className="border-b border-amber-200 bg-amber-50 px-4 py-2 text-sm text-amber-800">{error}</div> : null
}
