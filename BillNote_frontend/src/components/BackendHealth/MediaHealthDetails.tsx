import { useState } from 'react'
import { verifyMediaHealth } from '@/services/system'
import type { MediaHealth, QueueHealth } from '@/services/system'
import { mediaFailure } from './healthState'

export default function MediaHealthDetails({ media, queue, onRefresh }: {
  media?: Partial<MediaHealth>; queue?: QueueHealth; onRefresh?: () => void | Promise<void>
}) {
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [resultFailed, setResultFailed] = useState(false)
  const failure = mediaFailure(media, queue)
  const failed = failure.failed
  const label = media?.status === 'ok' ? '可用' : media?.status === 'error' ? '环境异常' : '验证中'
  const toolLabels: Record<string, string> = { ok: '可用', error: '异常', unknown: '待验证', checking: '验证中' }
  const verify = async () => {
    if (busy) return
    setBusy(true)
    setMessage('')
    try {
      const result = await verifyMediaHealth()
      setResultFailed(result.refresh?.status === 'read_failed' || result.refresh?.status === 'validation_failed')
      setMessage(result.refresh?.message || '后端未返回刷新结果，请更新后端后再检测')
      await onRefresh?.()
    } catch { setResultFailed(true); setMessage('检测失败，请检查后端连接后重试。') }
    finally { setBusy(false) }
  }
  return (
    <div className="min-w-0 space-y-2 text-xs">
      <div>媒体工具：{label}{queue?.paused ? ' · 队列已暂停' : ''}</div>
      {queue?.manual_paused && <div className="text-gray-600">生成队列已暂停。</div>}
      {media?.verified_at && <div className="text-gray-500">最近有效验证：{new Date(media.verified_at).toLocaleString()}</div>}
      {Object.entries(media?.tools || {}).map(([name, tool]) =>
        <div key={name} className="break-all text-gray-500">当前生效 {name}：{tool.path || '未找到路径'}<span className="whitespace-nowrap">（{toolLabels[tool.status] || '待验证'}）</span></div>
      )}
      {failed && <div className="break-words text-red-600">{failure.message}</div>}
      {queue?.counts && <div className="text-gray-500">等待 {queue.counts.queued || 0} · 执行 {queue.counts.running || 0}</div>}
      <button type="button" onClick={verify} disabled={busy || media?.checking}
        className="rounded border border-amber-300 px-3 py-1 text-amber-800 disabled:opacity-50">
        {busy || media?.checking ? '检测中…' : failed ? '检测并恢复' : '重新检测'}
      </button>
      {media?.refresh?.candidate_tools && media.refresh.applied === false &&
        <div className="space-y-1 break-all text-red-600">{Object.entries(media.refresh.candidate_tools).map(([name, tool]) =>
          <div key={name}>本次候选 {name}：{tool.path || '未找到路径'}（{toolLabels[tool.status] || '待验证'}，未生效）</div>
        )}</div>}
      {message && <div role="status" className={`break-words ${resultFailed ? 'text-red-600' : ''}`}>{message}</div>}
    </div>
  )
}
