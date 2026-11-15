import { useEffect, useRef, useState } from 'react'
import { isProjectDesktop, isDesktopWorkspace } from '@/utils/apiBase'

// 桌面端 Sidecar 健康度。监听 Tauri 侧的 backend-message / backend-error /
// backend-terminated / backend-restarted 事件，把 stdout/stderr 缓冲成 ring buffer，
// 同时维护进程运行状态。

const isTauri = typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window

export type LogLevel = 'info' | 'error'

export interface LogEntry {
  seq?: number
  service?: 'backend' | 'agent'
  level: LogLevel
  text: string
  ts: number
}

interface ProjectEntry { seq: number; ts: number; service: 'backend' | 'agent'; event: string; category: string; exit_code: number | null }
const events: Record<string, string> = { starting: '服务正在启动', ready: '服务已就绪', request_failed: '运行请求未完成',
  stopping: '服务正在正常收尾', exited: '服务已退出', close_failed: '退出保存未完成', output_skipped: '非安全诊断输出已忽略' }
const categories: Record<string, string> = { none: '', operation_failed: '操作失败', storage_unavailable: '存储不可用',
  request_rejected: '请求被拒绝', activity_not_settled: '活动尚未收尾', timeout: '等待超时', diagnostic_unavailable: '安全诊断暂不可用' }
export function safeProjectEntry(value: unknown): ProjectEntry | null {
  if (!value || typeof value !== 'object') return null
  const item = value as ProjectEntry
  if (!Number.isSafeInteger(item.seq) || item.seq < 1 || !Number.isSafeInteger(item.ts) || item.ts < 0 ||
    !['backend', 'agent'].includes(item.service) || !Object.prototype.hasOwnProperty.call(events, item.event) || !Object.prototype.hasOwnProperty.call(categories, item.category) ||
    (item.exit_code !== null && (item.event !== 'exited' || !Number.isSafeInteger(item.exit_code) || item.exit_code < 0 || item.exit_code > 0xffffffff)) ||
    Object.keys(item).some(key => !['seq','ts','service','event','category','exit_code'].includes(key))) return null
  return item
}
export function projectLog(item: ProjectEntry): LogEntry {
  return { seq: item.seq, ts: item.ts, service: item.service,
    level: item.event === 'request_failed' || item.event === 'close_failed' ? 'error' : 'info',
    text: events[item.event] + (categories[item.category] ? '：' + categories[item.category] : '') +
      (item.event === 'exited' && item.exit_code !== null ? `（退出码 ${item.exit_code}）` : '') }
}
export function mergeProjectEntries(previous: ProjectEntry[], incoming: unknown[]) {
  const values = new Map(previous.map(item => [item.seq, item]))
  for (const value of incoming) { const item = safeProjectEntry(value); if (item && !values.has(item.seq)) values.set(item.seq,item) }
  return [...values.values()].sort((a,b) => a.seq-b.seq).slice(-400)
}
export type ServiceStates = Record<string, { event: string; exitCode: number | null }>

export type BackendStatus = 'running' | 'terminated'

const MAX_LOG_LINES = 200

interface BackendEvents {
  serviceStates: ServiceStates
  status: BackendStatus
  exitCode: number | null
  logs: LogEntry[]
  /** 调 Tauri 命令重启 sidecar */
  restart: () => Promise<void>
  /** 复制全部日志到剪贴板 */
  copyLogs: () => Promise<boolean>
  isTauri: boolean
}

export function useBackendEvents(): BackendEvents {
  const [serviceStates, setServiceStates] = useState<ServiceStates>({})
  const [status, setStatus] = useState<BackendStatus>('running')
  const [exitCode, setExitCode] = useState<number | null>(null)
  const [logs, setLogs] = useState<LogEntry[]>([])
  // 用 ref 持有最新 logs 数组，append 时不被闭包陷阱卡到旧值
  const logsRef = useRef<LogEntry[]>([])
  // 主动重启期：Rust 在 kill 老 sidecar 前会 emit 'backend-restarting'。
  // 期间到达的 'backend-terminated' 是我们自己造成的，不要污染状态。
  const ignoreNextTerminatedRef = useRef(false)

  function append(entry: LogEntry) {
    const next = logsRef.current.concat(entry)
    if (next.length > MAX_LOG_LINES)
      next.splice(0, next.length - MAX_LOG_LINES)
    logsRef.current = next
    setLogs(next)
  }

  useEffect(() => {
    if (!isTauri) return

    let unlisteners: Array<() => void> = []
    let disposed = false
    if (isDesktopWorkspace) {
      const records = new Map<number, ProjectEntry>()
      const merge = (values: unknown[]) => {
        if (disposed) return
        const ordered = mergeProjectEntries([...records.values()], values)
        records.clear(); for (const item of ordered) records.set(item.seq,item)
        logsRef.current = ordered.map(projectLog); setLogs(logsRef.current)
        const states = new Map<string, ProjectEntry>()
        for (const item of ordered) if (['starting','ready','stopping','exited'].includes(item.event)) states.set(item.service,item)
        setServiceStates(Object.fromEntries([...states].map(([key,value]) => [key,{event:value.event,exitCode:value.exit_code}])))
        const exited = [...states.values()].find(item => item.event === 'exited')
        setStatus(exited ? 'terminated' : 'running'); setExitCode(exited?.exit_code ?? null)
      }
      void (async () => {
        const { listen } = await import('@tauri-apps/api/event')
        const off = await listen<unknown>('project-diagnostic', message => merge([message.payload]))
        if (disposed) { off(); return }
        unlisteners.push(off)
        const { invoke } = await import('@tauri-apps/api/core')
        const replay = await invoke<unknown[]>('project_diagnostic_snapshot')
        merge(replay)
      })().catch(() => {
        if (!disposed) append({ level: 'error', ts: Date.now(), text: '安全诊断接线暂未就绪，请正常关闭重开后核对' })
      })
      return () => { disposed = true; unlisteners.forEach(off => off()) }
    }

    ;(async () => {
      const { listen } = await import('@tauri-apps/api/event')

      const offMsg = await listen<string>('backend-message', event => {
        append({ level: 'info', text: stripQuotes(event.payload), ts: Date.now() })
      })
      const offErr = await listen<string>('backend-error', event => {
        append({ level: 'error', text: stripQuotes(event.payload), ts: Date.now() })
      })
      const offRestarting = await listen('backend-restarting', () => {
        // 紧接着到达的 terminated 是我们主动 kill 老 sidecar 引发的，跳过 3s
        ignoreNextTerminatedRef.current = true
        setTimeout(() => { ignoreNextTerminatedRef.current = false }, 3000)
        append({ level: 'info', text: '[Backend restarting]', ts: Date.now() })
      })
      const offTerm = await listen<number | null>('backend-terminated', event => {
        // 主动重启窗口内的 terminated 是预期副作用，仅记日志、不改状态
        if (ignoreNextTerminatedRef.current) {
          ignoreNextTerminatedRef.current = false
          append({
            level: 'info',
            text: `[Backend terminated, restart in progress] code=${event.payload ?? 'unknown'}`,
            ts: Date.now(),
          })
          return
        }
        setStatus('terminated')
        setExitCode(event.payload ?? null)
        append({
          level: 'error',
          text: `[Backend terminated] code=${event.payload ?? 'unknown'}`,
          ts: Date.now(),
        })
      })
      const offRestart = await listen('backend-restarted', () => {
        setStatus('running')
        setExitCode(null)
        append({ level: 'info', text: '[Backend restarted]', ts: Date.now() })
      })

      unlisteners = [offMsg, offErr, offRestarting, offTerm, offRestart]
    })()

    return () => {
      unlisteners.forEach(fn => fn())
    }
  }, [])

  async function restart() {
    if (!isTauri) return
    if (isProjectDesktop) throw new Error('项目服务请通过正常关闭并重开恢复')
    const { invoke } = await import('@tauri-apps/api/core')
    try {
      await invoke('restart_backend_sidecar')
    }
    catch (e) {
      append({ level: 'error', text: `[Restart failed] ${(e as Error).message ?? e}`, ts: Date.now() })
      throw e
    }
  }

  async function copyLogs() {
    const text = logsRef.current
      .map(l => `${isDesktopWorkspace ? new Date(l.ts).toLocaleTimeString('zh-CN', {hour12:false}) : new Date(l.ts).toISOString().slice(11, 19)} ${l.service ? '[' + (l.service === 'backend' ? '主后端' : '学习服务') + '] ' : ''}${l.level === 'error' ? 'E' : 'I'} ${l.text}`)
      .join('\n')
    try {
      await navigator.clipboard.writeText(text)
      return true
    }
    catch {
      return false
    }
  }

  return { status, exitCode, logs, restart, copyLogs, isTauri, serviceStates }
}

// Rust 早期版本 emit 时把 stdout 包了一层 '...'，新版本已经直接 emit 原文。
// 这里做兼容：去掉外层单引号（如果有的话）。
function stripQuotes(s: string): string {
  if (typeof s !== 'string') return String(s)
  if (s.length >= 2 && s.startsWith("'") && s.endsWith("'"))
    return s.slice(1, -1)
  return s
}
