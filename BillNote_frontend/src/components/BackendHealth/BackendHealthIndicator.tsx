import { useEffect, useState } from 'react'
import { useBackendEvents } from './useBackendEvents'
import BackendLogPanel from './BackendLogPanel'
import type { SysHealth } from '@/services/system'
import { apiUrl, isDesktopWorkspace } from '@/utils/apiBase'

// 健康度判定：
// - 绿：sidecar running 且 /sys_health 通
// - 黄：sidecar running 但 /sys_health 失败 (ffmpeg 缺等)
// - 红：sidecar terminated 或 /sys_health 连续 3 次失败

type Health = 'green' | 'yellow' | 'red' | 'unknown'

const HEALTH_POLL_MS = 5000
// 路径不带 /api/，因为 backendBase() 已经把它包进 baseURL 了（同 axios 实例的语义）。
// 之前写 '/api/sys_health' + base='http://host/api' = 双 /api → 一直 404。
const SYS_HEALTH_PATH = '/sys_health'

function backendBase(): string {
  // 与 utils/request.ts 的 baseURL 计算保持一致：env 没设走 '/api' 兜底。
  return apiUrl('').replace(/\/$/, '')
}

const BackendHealthIndicator = () => {
  const { status, isTauri, exitCode, logs, restart, copyLogs, serviceStates } = useBackendEvents()
  const [open, setOpen] = useState(false)
  const [healthCheckFailures, setHealthCheckFailures] = useState(0)
  const [lastHealthOk, setLastHealthOk] = useState<boolean | null>(null)
  const [snapshot, setSnapshot] = useState<SysHealth | null>(null)

  // 仅在 Tauri 环境挂指示器；纯 web 用户由 useCheckBackend 接管
  useEffect(() => {
    if (!isTauri) return
    let mounted = true
    let busy = false
    let controller: AbortController | null = null
    let disconnected = false

    async function ping() {
      if (busy) return
      busy = true
      controller = new AbortController()
      const timeout = setTimeout(() => controller?.abort(), 8000)
      try {
        const res = await fetch(`${backendBase()}${SYS_HEALTH_PATH}`, { signal: controller.signal })
        const ok = res.ok
        if (!mounted) return
        if (ok) {
          const body = await res.json()
          if (!mounted) return
          if (body.code !== 0) throw new Error('健康响应无效')
          setSnapshot(body.data)
          setHealthCheckFailures(0)
          setLastHealthOk(true)
          if (disconnected) window.dispatchEvent(new Event('bilinote-backend-reconnected'))
          disconnected = false
        }
        else {
          disconnected = true
          setHealthCheckFailures(c => c + 1)
          setLastHealthOk(false)
        }
      }
      catch {
        if (!mounted) return
        disconnected = true
        setHealthCheckFailures(c => c + 1)
        setLastHealthOk(false)
      }
      finally { clearTimeout(timeout); busy = false }
    }

    ping()
    const t = setInterval(ping, HEALTH_POLL_MS)
    return () => {
      mounted = false
      clearInterval(t)
      controller?.abort()
    }
  }, [isTauri])

  if (!isTauri) return null

  const health: Health = (() => {
    if (status === 'terminated') return 'red'
    if (healthCheckFailures >= 3) return 'red'
    if (lastHealthOk === false) return 'yellow'
    if (snapshot && (snapshot.media_health?.status !== 'ok' || snapshot.db !== 'ok' || snapshot.queue?.environment_paused)) return 'yellow'
    if (lastHealthOk === true) return 'green'
    return 'unknown'
  })()

  const colorMap: Record<Health, string> = {
    green: 'bg-green-500',
    yellow: 'bg-amber-500',
    red: 'bg-red-500',
    unknown: 'bg-gray-400',
  }

  const labelMap: Record<Health, string> = {
    green: snapshot?.queue?.manual_paused ? '后端运行正常 · 用户已暂停任务派发' : '后端运行正常',
    yellow: '后端运行中（部分检查未通过）',
    red: status === 'terminated' ? `${isDesktopWorkspace ? '服务已退出，请查看详情' : '后端已退出'} (code=${exitCode ?? 'unknown'})` : '后端无响应',
    unknown: '后端状态未知',
  }

  return (
    <>
      <button
        className="fixed right-3 bottom-3 z-[9998] flex items-center gap-2 rounded-full border bg-white px-3 py-1.5 text-xs shadow hover:shadow-md"
        title={labelMap[health]}
        onClick={() => setOpen(true)}
      >
        <span className={`inline-block h-2 w-2 rounded-full ${colorMap[health]}${health === 'red' || health === 'yellow' ? ' animate-pulse' : ''}`} />
        <span className="text-gray-700">{isDesktopWorkspace ? '服务状态' : '后端'}</span>
      </button>

      {open && (
        <BackendLogPanel
          status={status}
          exitCode={exitCode}
          logs={logs}
          serviceStates={serviceStates}
          health={health}
          onRestart={restart}
          onCopyLogs={copyLogs}
          onClose={() => setOpen(false)}
          media={snapshot?.media_health}
          queue={snapshot?.queue}
        />
      )}
    </>
  )
}

export default BackendHealthIndicator
