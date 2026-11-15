import { useState } from 'react'
import { usePersistenceStatus } from '@/hooks/usePersistenceStatus'
import { retryPersistence, persistenceErrorMessage } from '@/store/persistenceStatus'

export default function PersistenceNotice() {
  const status = usePersistenceStatus()
  const [busy, setBusy] = useState(false)
  const [retryError, setRetryError] = useState('')
  const domains = [['历史', status.history], ['阅读位置', status.reading], ['问答', status.chat]] as const
  const failures = domains.filter(([, domain]) => domain.read === 'error' || domain.write === 'error')
  const loading = domains.some(([, domain]) => domain.read === 'loading')
  const unsaved = failures.some(([, domain]) => domain.write === 'error')
  if (!failures.length && !loading) return null
  const retry = async () => {
    if (busy) return
    setBusy(true)
    setRetryError('')
    try { await retryPersistence() }
    catch (error) { setRetryError(persistenceErrorMessage(error)) }
    finally { setBusy(false) }
  }
  return (
    <div role={failures.length ? 'alert' : 'status'} className="fixed top-8 left-1/2 z-[10000] w-[min(94vw,640px)] -translate-x-1/2 rounded border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-950 shadow">
      <div className="font-medium">{failures.length ? unsaved ? '保存待确认，请重试' : '资料读取失败，请重试' : '正在读取笔记…'}</div>
      {failures.map(([name, domain]) => <div key={name} className="break-words">{name}：{domain.message || '存储不可用'}（{domain.read === 'error' ? '读取失败' : '改动待保存'}）</div>)}
      {failures.length > 0 && <>
        <div className="text-xs">保存恢复后即可继续编辑。</div>
        <button type="button" disabled={busy} onClick={() => void retry()} className="mt-2 rounded border border-amber-500 px-3 py-1 disabled:opacity-50">{busy ? '正在重试…' : '重试读取／保存'}</button>
      </>}
      {retryError && <div className="text-red-700">重试未完成：{retryError}</div>}
    </div>
  )
}
