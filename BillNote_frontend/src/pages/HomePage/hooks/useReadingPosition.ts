import { useCallback, useLayoutEffect, useState } from 'react'
import toast from 'react-hot-toast'
import {
  captureReadingPosition,
  contentIdentity,
  resolveReadingTop,
  type ReadingPosition,
} from '../utils/readingPosition'
import { readingKey, readingPositions, registerReadingFlush } from '@/store/readingPosition'
import { getPersistenceStatus } from '@/store/persistenceStatus'
import { isNoteRepository } from '@/store/noteRepository'

const warned = new Set<string>()
function report(error: unknown, action: 'read' | 'write' = 'write') {
  console.error(action === 'read' ? '阅读位置读取未完成：' : '阅读位置保存未完成：', error)
  if (!warned.has(action)) {
    warned.add(action)
    toast.error(action === 'read' ? '阅读位置读取失败，请重试。'
      : '无法保存阅读位置，改动尚未确认；请重试保存后退出')
  }
}

export function useReadingPosition({
  taskId,
  version = '',
  kind,
  content,
  enabled = true,
}: {
  taskId?: string
  version?: string
  kind: 'markdown' | 'transcript'
  content: string
  enabled?: boolean
}) {
  const [viewport, setViewport] = useState<HTMLDivElement | null>(null)
  const viewportRef = useCallback((node: HTMLDivElement | null) => setViewport(node), [])
  const key = taskId ? readingKey(taskId, kind, version) : ''
  const identity = `${key}:${contentIdentity(content)}`

  useLayoutEffect(() => {
    if (!viewport || !taskId || !enabled || !content) return
    let active = true
    let ready = false
    let restoring = true
    let interrupted = false
    let applying = false
    let snapshot: ReadingPosition | null = readingPositions.peek(key) || null
    let width = viewport.clientWidth
    let saveTimer: ReturnType<typeof setTimeout> | undefined
    let frame = 0
    const deadline = Date.now() + 4000
    // Radix 滚动条是视口的兄弟节点；在整块滚动区捕获主动拖动。
    const interactionRoot = viewport.parentElement || viewport
    const ownsViewport = () => viewport.dataset.readingIdentity === identity
    const capture = () => {
      if (ready && ownsViewport() && !restoring) snapshot = captureReadingPosition(viewport)
    }
    const persist = () => {
      clearTimeout(saveTimer)
      saveTimer = undefined
      capture()
      if (ready && snapshot) return readingPositions.save(key, snapshot)
      return Promise.resolve()
    }
    const persistSafely = () => { if (!getPersistenceStatus().closing) void persist().catch(report) }
    const apply = () => {
      if (!active || !ownsViewport()) return
      applying = true
      viewport.scrollTop = resolveReadingTop(viewport, snapshot)
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        applying = false
      })
    }
    const interrupt = () => {
      interrupted = true
      restoring = false
      ready = true
      capture()
    }
    const onKey = (event: KeyboardEvent) => {
      if (
        ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key) &&
        !event.altKey
      )
        interrupt()
    }
    const onScroll = () => {
      if (getPersistenceStatus().closing || !ready || restoring || applying) return
      capture()
      // 持续滚动也定期落盘，不采用无限推迟的纯防抖。
      if (!saveTimer) saveTimer = setTimeout(persistSafely, 500)
    }
    const resize = new ResizeObserver(() => {
      if (!ready || !active || !ownsViewport()) return
      const widthChanged = Math.abs(width - viewport.clientWidth) > 1
      width = viewport.clientWidth
      if ((restoring && !interrupted && Date.now() < deadline) || widthChanged) apply()
    })
    viewport.addEventListener('scroll', onScroll, { passive: true })
    viewport.addEventListener('wheel', interrupt, { passive: true })
    interactionRoot.addEventListener('pointerdown', interrupt, { passive: true })
    viewport.addEventListener('touchstart', interrupt, { passive: true })
    viewport.addEventListener('keydown', onKey)
    window.addEventListener('pagehide', persistSafely)
    window.addEventListener('blur', persistSafely)
    const onVisibility = () => {
      if (document.hidden) persistSafely()
    }
    document.addEventListener('visibilitychange', onVisibility)
    resize.observe(viewport)
    const root = viewport.querySelector('[data-reading-root]')
    if (root) resize.observe(root)
    const onLoad = () => {
      if (restoring && !interrupted && Date.now() < deadline) apply()
    }
    viewport.addEventListener('load', onLoad, true)
    const unregister = registerReadingFlush(persist)
    const settleTimer = setTimeout(() => {
      restoring = false
      if (ready) {
        capture()
        persistSafely()
      }
    }, 4000)
    void readingPositions
      .load(key)
      .then(saved => {
        if (getPersistenceStatus().closing || !active || !ownsViewport() || interrupted) return
        snapshot = saved
        ready = true
        apply()
      })
      .catch(error => {
        if (!active) return
        if (!isNoteRepository || !getPersistenceStatus().closing) report(error, 'read')
        if (active) {
          // 新仓库纯读取失败不制造脏写；用户已主动滚动的改动仍须取得保存收据。
          ready = isNoteRepository ? interrupted : true
          restoring = false
        }
      })
    return () => {
      persistSafely()
      active = false
      clearTimeout(settleTimer)
      clearTimeout(saveTimer)
      cancelAnimationFrame(frame)
      resize.disconnect()
      unregister()
      viewport.removeEventListener('scroll', onScroll)
      viewport.removeEventListener('wheel', interrupt)
      interactionRoot.removeEventListener('pointerdown', interrupt)
      viewport.removeEventListener('touchstart', interrupt)
      viewport.removeEventListener('keydown', onKey)
      viewport.removeEventListener('load', onLoad, true)
      window.removeEventListener('pagehide', persistSafely)
      window.removeEventListener('blur', persistSafely)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [viewport, taskId, key, identity, content, enabled])
  return { viewportRef, viewportProps: { 'data-reading-identity': identity } }
}
