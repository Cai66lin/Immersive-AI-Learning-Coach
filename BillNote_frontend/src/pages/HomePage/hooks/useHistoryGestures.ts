import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import type { TaskGroup } from '../utils/taskGroups'
import type { DropPosition } from '../utils/taskOrder'

interface Options {
  enabled: boolean
  groups: TaskGroup[]
  selectedIds: Set<string>
  collapsed: Set<string>
  onSelection: (ids: string[]) => void
  onExpand: (groupId: string) => void
  onDrop: (ids: string[], target: DropPosition) => void
}

interface Rectangle {
  left: number
  top: number
  width: number
  height: number
}
interface Visual {
  kind: 'box' | 'drag'
  x: number
  y: number
  box?: Rectangle
  ids: string[]
  hiddenCount: number
  target: DropPosition | null
}
interface Gesture {
  pointerId: number
  kind: 'box' | 'drag'
  active: boolean
  startX: number
  startY: number
  anchorY: number
  x: number
  y: number
  append: boolean
  snapshot: string[]
  ids: string[]
  hiddenCount: number
  target: DropPosition | null
  viewport: HTMLElement
}

const INTERACTIVE =
  'button,input,select,textarea,a,[role="button"],[role="checkbox"],[data-history-control]'

/** 手势只维护临时状态，有效放置时才向持久 store 提交。 */
export function useHistoryGestures(options: Options) {
  const rootRef = useRef<HTMLDivElement>(null)
  const latest = useRef(options)
  latest.current = options
  const gesture = useRef<Gesture | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const hoverTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const hoverGroup = useRef<string | null>(null)
  const frame = useRef(0)
  const suppressUntil = useRef(0)
  const [visual, setVisual] = useState<Visual | null>(null)

  useEffect(() => {
    const element = rootRef.current
    if (!element || !options.enabled) return
    const root = element
    let previousTime = 0
    let oldUserSelect: string | null = null

    const clear = (cancel: boolean) => {
      const current = gesture.current
      gesture.current = null
      if (timer.current) clearTimeout(timer.current)
      if (hoverTimer.current) clearTimeout(hoverTimer.current)
      timer.current = null
      hoverTimer.current = null
      hoverGroup.current = null
      cancelAnimationFrame(frame.current)
      frame.current = 0
      previousTime = 0
      if (oldUserSelect !== null) document.body.style.userSelect = oldUserSelect
      oldUserSelect = null
      if (current) {
        current.viewport.removeEventListener('scroll', update)
        if (current.active) {
          suppressUntil.current = Date.now() + 400
          if (cancel) latest.current.onSelection(current.snapshot)
        }
        if (root.hasPointerCapture(current.pointerId)) root.releasePointerCapture(current.pointerId)
      }
      setVisual(null)
    }

    const getTarget = (current: Gesture): DropPosition | null => {
      const bounds = current.viewport.getBoundingClientRect()
      if (
        current.x < bounds.left ||
        current.x > bounds.right ||
        current.y < bounds.top ||
        current.y > bounds.bottom
      )
        return null
      const element = document.elementFromPoint(current.x, current.y)
      if (!(element instanceof Element) || !root.contains(element)) return null
      const card = element.closest<HTMLElement>('[data-history-card]')
      if (card) {
        const anchorId = card.dataset.historyCard!
        if (current.ids.includes(anchorId)) return null
        const rect = card.getBoundingClientRect()
        return {
          groupId: card.dataset.groupId!,
          anchorId,
          side: current.y < (rect.top + rect.bottom) / 2 ? 'before' : 'after',
        }
      }
      const target = element.closest<HTMLElement>('[data-drop-group],[data-drop-empty]')
      if (target) return { groupId: target.dataset.dropGroup || target.dataset.dropEmpty! }
      return null
    }

    function update() {
      const current = gesture.current
      if (!current?.active) return
      if (current.kind === 'box') {
        const startY = current.anchorY - current.viewport.scrollTop
        const left = Math.min(current.startX, current.x)
        const top = Math.min(startY, current.y)
        const right = Math.max(current.startX, current.x)
        const bottom = Math.max(startY, current.y)
        const hits = [...root.querySelectorAll<HTMLElement>('[data-history-card]')]
          .filter(card => {
            const r = card.getBoundingClientRect()
            return r.right >= left && r.left <= right && r.bottom >= top && r.top <= bottom
          })
          .map(card => card.dataset.historyCard!)
        latest.current.onSelection(
          current.append ? [...new Set([...current.snapshot, ...hits])] : hits
        )
        const bounds = current.viewport.getBoundingClientRect()
        const list = root.getBoundingClientRect()
        const clipLeft = Math.max(left, bounds.left)
        const clipTop = Math.max(top, bounds.top, list.top)
        setVisual({
          ...current,
          box: {
            left: clipLeft,
            top: clipTop,
            width: Math.max(0, Math.min(right, bounds.right) - clipLeft),
            height: Math.max(0, Math.min(bottom, bounds.bottom) - clipTop),
          },
        })
      } else {
        current.target = getTarget(current)
        const groupId = current.target?.groupId || null
        if (hoverGroup.current !== groupId) {
          if (hoverTimer.current) clearTimeout(hoverTimer.current)
          hoverTimer.current = null
          hoverGroup.current = groupId
          if (groupId && latest.current.collapsed.has(groupId)) {
            hoverTimer.current = setTimeout(() => {
              if (gesture.current?.active) {
                latest.current.onExpand(groupId)
                hoverTimer.current = null
              }
            }, 500)
          }
        }
        setVisual({ ...current })
      }
    }

    const tick = (time: number) => {
      const current = gesture.current
      if (!current?.active) return
      const r = current.viewport.getBoundingClientRect()
      const elapsed = Math.min(32, previousTime ? time - previousTime : 16)
      previousTime = time
      const edge = 36
      if (
        current.x >= r.left &&
        current.x <= r.right &&
        current.y >= r.top - edge &&
        current.y <= r.bottom + edge
      ) {
        const speed =
          current.y < r.top + edge
            ? -Math.min(1, (r.top + edge - current.y) / edge)
            : current.y > r.bottom - edge
              ? Math.min(1, (current.y - r.bottom + edge) / edge)
              : 0
        current.viewport.scrollTop += speed * elapsed * 0.65
      }
      update()
      frame.current = requestAnimationFrame(tick)
    }

    const activate = () => {
      const current = gesture.current
      if (!current) return
      current.active = true
      // 成立后才捕获指针，待长按阶段不能改写短点击的卡片目标。
      root.setPointerCapture(current.pointerId)
      oldUserSelect = document.body.style.userSelect
      document.body.style.userSelect = 'none'
      if (current.kind === 'drag') latest.current.onSelection(current.ids)
      current.viewport.addEventListener('scroll', update)
      update()
      frame.current = requestAnimationFrame(tick)
    }

    const down = (event: PointerEvent) => {
      if (!event.isPrimary || event.button !== 0 || gesture.current || !latest.current.enabled)
        return
      const element = event.target
      if (!(element instanceof Element)) return
      const handle = element.closest<HTMLElement>('[data-drag-handle]')
      if (!handle && element.closest(INTERACTIVE)) return
      const viewport = root.closest<HTMLElement>('[data-radix-scroll-area-viewport]') || root
      const requested = handle?.dataset.dragHandle
      const selected = latest.current.selectedIds
      const allIds = latest.current.groups.flatMap(group =>
        group.members.map(member => member.task.id)
      )
      const ids = requested
        ? selected.has(requested)
          ? allIds.filter(id => selected.has(id))
          : [requested]
        : []
      const rendered = new Set(
        [...root.querySelectorAll<HTMLElement>('[data-history-card]')].map(
          card => card.dataset.historyCard
        )
      )
      gesture.current = {
        pointerId: event.pointerId,
        kind: handle ? 'drag' : 'box',
        active: false,
        startX: event.clientX,
        startY: event.clientY,
        anchorY: event.clientY + viewport.scrollTop,
        x: event.clientX,
        y: event.clientY,
        append: event.ctrlKey,
        snapshot: [...selected],
        ids,
        hiddenCount: ids.filter(id => !rendered.has(id)).length,
        target: null,
        viewport,
      }
      if (handle) event.preventDefault()
      else timer.current = setTimeout(activate, 300)
    }

    const move = (event: PointerEvent) => {
      const current = gesture.current
      if (!current || event.pointerId !== current.pointerId) return
      current.x = event.clientX
      current.y = event.clientY
      const distance = Math.hypot(current.x - current.startX, current.y - current.startY)
      if (!current.active && distance > 6) {
        if (current.kind === 'drag') activate()
        else {
          suppressUntil.current = Date.now() + 400
          clear(false)
          return
        }
      }
      if (current.active) {
        event.preventDefault()
        update()
      }
    }

    const up = (event: PointerEvent) => {
      const current = gesture.current
      if (!current || event.pointerId !== current.pointerId) return
      if (current.active) {
        current.x = event.clientX
        current.y = event.clientY
        update()
      }
      const commit = current.active && current.kind === 'drag' && current.target
      try {
        if (commit) latest.current.onDrop(current.ids, current.target!)
      } finally {
        clear(current.active && current.kind === 'drag' && !commit)
      }
    }
    const cancel = () => clear(true)
    const key = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && gesture.current) {
        event.preventDefault()
        cancel()
      }
    }
    root.addEventListener('pointerdown', down)
    window.addEventListener('pointermove', move, { passive: false })
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', cancel)
    root.addEventListener('lostpointercapture', cancel)
    window.addEventListener('blur', cancel)
    window.addEventListener('keydown', key)
    return () => {
      clear(true)
      root.removeEventListener('pointerdown', down)
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', cancel)
      root.removeEventListener('lostpointercapture', cancel)
      window.removeEventListener('blur', cancel)
      window.removeEventListener('keydown', key)
    }
  }, [options.enabled])

  return {
    rootRef,
    visual,
    onClickCapture: (event: ReactPointerEvent | React.MouseEvent) => {
      if (Date.now() < suppressUntil.current) {
        event.preventDefault()
        event.stopPropagation()
      }
    },
  }
}
