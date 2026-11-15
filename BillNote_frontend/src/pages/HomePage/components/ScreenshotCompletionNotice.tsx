import { useState } from 'react'
import type { Completion, Repair } from '@/store/taskStore'
import { useTaskStore } from '@/store/taskStore'
import { repairScreenshots } from '@/services/note'
import toast from 'react-hot-toast'

export default function ScreenshotCompletionNotice({ taskId, completion, repair, current }: {
  taskId: string; completion?: Completion | null; repair?: Repair | null; current: boolean
}) {
  const [busy, setBusy] = useState(false)
  if (completion?.status !== 'partial') return null
  const exhausted = repair && ['failed', 'interrupted'].includes(repair.state)
  const fix = async () => {
    if (busy) return
    setBusy(true)
    try {
      const response = await repairScreenshots(taskId)
      useTaskStore.getState().updateTaskContent(taskId, { repair: response.repair })
      toast.success('补图任务已提交')
    } catch { toast.error('补图未提交，请确认当前任务和后端状态') }
    finally { setBusy(false) }
  }
  return (
    <section className="mx-2 my-2 min-w-0 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
      <div>笔记不完整：文字已保留，图片成功 {completion.succeeded} 张，缺少 {completion.failed} 张。</div>
      <div className="mt-1 text-xs">{current ? (
        repair?.state === 'running' ? '正在补图，仅修补缺图位置' : exhausted ?
          `自动补图已停止（已尝试 ${repair.automatic_attempts}/2 次），可手动再补一次` : '缺图已进入队列，正常生成任务优先'
      ) : '正在查看历史版本；最新补图结果请切换到新版本。'}</div>
      <details className="mt-2 text-xs"><summary className="cursor-pointer">查看缺图位置与原因</summary>
        <ul className="mt-1 space-y-1 break-words">{completion.items.filter(item => !item.url).map((item, index) =>
          <li key={index}>{Math.floor(item.timestamp / 60)}:{String(item.timestamp % 60).padStart(2, '0')} · {item.reason || '截图尚未完成'}</li>
        )}</ul>
      </details>
      {current && exhausted && <button type="button" onClick={fix} disabled={busy}
        className="mt-2 rounded border border-amber-300 px-2 py-1 text-xs disabled:opacity-50">{busy ? '提交中…' : '仅补缺图一次'}</button>}
    </section>
  )
}
