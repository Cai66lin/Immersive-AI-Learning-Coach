import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { getQueueStatus, setQueuePaused, type QueueHealth } from '@/services/system'
import toast from 'react-hot-toast'

/** 工作区的用户全局意图入口，不解除单篇暂停或媒体门禁。 */
export default function TaskQueueControls() {
  const [queue, setQueue] = useState<QueueHealth | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const mounted = useRef(true)
  const changing = useRef(false)
  const polling = useRef(false)
  const revision = useRef(0)

  const read = async () => {
    if (polling.current || changing.current) return
    polling.current = true
    const stamp = revision.current
    try {
      const snapshot = await getQueueStatus()
      if (mounted.current && stamp === revision.current) {
        setQueue(snapshot)
        setError('')
      }
    } catch {
      if (mounted.current && stamp === revision.current)
        setError('任务控制暂未连接，请确认使用配套的新后端')
    } finally {
      polling.current = false
    }
  }

  useEffect(() => {
    mounted.current = true
    void read()
    const timer = setInterval(() => void read(), 5000)
    return () => {
      mounted.current = false
      clearInterval(timer)
    }
  }, [])

  const change = async () => {
    if (changing.current || !queue) return
    changing.current = true
    revision.current += 1
    setBusy(true)
    try {
      const snapshot = await setQueuePaused(!queue.manual_paused)
      if (mounted.current) {
        setQueue(snapshot)
        setError('')
        toast(
          snapshot.manual_paused
            ? '全局暂停已登记，运行中阶段结束后暂停'
            : '已解除全局暂停；单独暂停的笔记可逐篇继续。'
        )
      }
    } catch (failure) {
      if (mounted.current)
        toast.error(
          `全局控制未确认：${failure instanceof Error ? failure.message : String(failure)}`
        )
    } finally {
      changing.current = false
      if (mounted.current) setBusy(false)
    }
  }

  const counts = queue?.control_counts || {}
  return (
    <section
      aria-label="全局任务队列"
      className="min-w-0 space-y-1.5 rounded-md border border-neutral-200 bg-neutral-50 p-2.5 text-xs"
    >
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <span className="font-medium">
          生成队列 ·{' '}
          {queue?.manual_paused
            ? '全局已暂停'
            : queue?.environment_paused
              ? '等待媒体环境'
              : queue
                ? '正常调度'
                : '连接中'}
        </span>
        <Button
          type="button"
          variant="outline"
          className="h-7 px-2 text-xs"
          disabled={busy || !queue?.ready}
          onClick={() => void change()}
        >
          {busy ? '正在登记…' : queue?.manual_paused ? '继续全部' : '暂停全部'}
        </Button>
      </div>
      <p className="break-words text-neutral-500">
        等待 {counts.queued || 0} · 运行 {counts.running || 0} · 暂停中 {counts.pausing || 0} ·
        已暂停 {counts.paused || 0} · 中断 {counts.interrupted || 0}
      </p>
      {queue?.pause_reasons?.length ? (
        <p className="break-words text-amber-700">
          {queue.pause_reasons.map(reason => reason.message).join('；')}
        </p>
      ) : null}
      {queue?.manual_paused && (
        <p className="text-neutral-500">可继续添加笔记；单独暂停的任务需逐篇继续。</p>
      )}
      {error && (
        <div className="flex flex-wrap items-center gap-2 text-red-600">
          <span>{error}</span>
          <button type="button" className="underline" onClick={() => void read()}>
            重新连接
          </button>
        </div>
      )}
    </section>
  )
}
