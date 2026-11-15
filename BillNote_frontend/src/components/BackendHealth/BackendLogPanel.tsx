import { useEffect, useRef, useState } from 'react'
import type { LogEntry, BackendStatus, ServiceStates } from './useBackendEvents'
import type { MediaHealth, QueueHealth } from '@/services/system'
import MediaHealthDetails from './MediaHealthDetails'
import { isProjectDesktop, isDesktopWorkspace } from '@/utils/apiBase'

interface Props {
  serviceStates?: ServiceStates
  status: BackendStatus
  exitCode: number | null
  logs: LogEntry[]
  health: 'green' | 'yellow' | 'red' | 'unknown'
  onRestart: () => Promise<void>
  onCopyLogs: () => Promise<boolean>
  onClose: () => void
  media?: MediaHealth
  queue?: QueueHealth
}

const BackendLogPanel = ({ status, exitCode, logs, health, onRestart, onCopyLogs, onClose, media, queue, serviceStates = {} }: Props) => {
  const [restarting, setRestarting] = useState(false)
  const [copied, setCopied] = useState(false)
  const scrollRef = useRef<HTMLDivElement>(null)

  // 新日志进来自动滚到底
  useEffect(() => {
    if (scrollRef.current)
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight
  }, [logs])

  async function handleRestart() {
    setRestarting(true)
    try { await onRestart() }
    catch { /* errors already in log via useBackendEvents */ }
    finally { setRestarting(false) }
  }

  async function handleCopy() {
    const ok = await onCopyLogs()
    setCopied(ok)
    setTimeout(() => setCopied(false), 1500)
  }

  return (
    <>
      {/* 半透明遮罩 */}
      <div className="fixed inset-0 z-[9998] bg-black/20" onClick={onClose} />

      <aside className="fixed right-0 bottom-0 top-0 z-[9999] flex w-[480px] max-w-[90vw] flex-col border-l bg-white shadow-2xl">
        <header className="flex items-center justify-between border-b px-4 py-3">
          <div>
            <h2 className="text-base font-semibold">{isDesktopWorkspace ? '服务运行状态' : '后端运行状态'}</h2>
            {isDesktopWorkspace && <div className="mt-1 flex gap-3 text-xs text-neutral-500">
              {(['backend','agent'] as const).map(source => <span key={source}>{source === 'backend' ? '主后端' : '学习服务'}：
                {({starting:'启动中',ready:'已就绪',stopping:'收尾中',exited:'已退出'} as Record<string,string>)[serviceStates[source]?.event] ?? '等待状态'}
                {serviceStates[source]?.event === 'exited' ? `（${serviceStates[source].exitCode ?? '未知'}）` : ''}</span>)}
            </div>}
            <div className="mt-0.5 text-xs text-gray-500">
              {status === 'terminated'
                ? `${isDesktopWorkspace ? '有服务已退出' : '已退出'}（退出码 ${exitCode ?? 'unknown'}）`
                : health === 'red'
                  ? '运行中但无响应'
                  : health === 'yellow'
                    ? '运行中，部分系统检查未通过'
                    : '运行正常'}
            </div>
          </div>
          <button className="rounded p-1 text-gray-500 hover:bg-gray-100" onClick={onClose}>✕</button>
        </header>

        <div className="flex items-center gap-2 border-b px-4 py-2">
          <button
            className="rounded bg-blue-600 px-3 py-1 text-sm text-white hover:bg-blue-700 disabled:opacity-50"
            disabled={restarting || isProjectDesktop}
            onClick={handleRestart}
          >
            {isProjectDesktop ? '项目服务请正常关闭重开' : restarting ? '正在保存…' : isDesktopWorkspace ? '保存并重启应用' : '重启后端'}
          </button>
          <button
            className="rounded bg-gray-100 px-3 py-1 text-sm text-gray-700 hover:bg-gray-200"
            onClick={handleCopy}
          >
            {copied ? '已复制 ✓' : '复制日志'}
          </button>
          <span className="ml-auto text-xs text-gray-400">
            最近 {logs.length} 条记录
          </span>
        </div>

        <div className="border-b bg-amber-50/40 px-4 py-3"><MediaHealthDetails media={media} queue={queue} /></div>
        <div
          ref={scrollRef}
          className="flex-1 overflow-auto bg-gray-900 p-3 font-mono text-xs text-gray-100"
        >
          {logs.length === 0 ? (
            <div className="text-gray-500 italic">暂无日志输出</div>
          ) : (
            logs.map((l, i) => (
              <div
                key={`${l.ts}-${i}`}
                className={`whitespace-pre-wrap break-all leading-snug ${l.level === 'error' ? 'text-red-300' : 'text-gray-100'}`}
              >
                <span className="mr-2 text-gray-500">
                  {isDesktopWorkspace ? new Date(l.ts).toLocaleTimeString('zh-CN', { hour12: false }) : new Date(l.ts).toISOString().slice(11,19)}
                </span>
                {l.service && <span className="mr-2 text-sky-300">{l.service === 'backend' ? '主后端' : '学习服务'}</span>}
                {l.text}
              </div>
            ))
          )}
        </div>

        <footer className="border-t px-4 py-2 text-xs text-gray-500">
          媒体工具异常时，可点击“重新检测”。
        </footer>
      </aside>
    </>
  )
}

export default BackendLogPanel
